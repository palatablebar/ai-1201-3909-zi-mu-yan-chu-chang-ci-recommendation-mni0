from dataclasses import dataclass
from math import atan2, degrees, hypot

from ..model import ContractError, integer, mapping, number, reject, sequence, text
from .contracts import ItemAssessment


@dataclass(frozen=True)
class Optical:
    maximum_angle: float
    min_width: float
    maximum_distance: float
    lean: float


def settings(option):
    return Optical(number(option.get('maximum_angle',43),'maximum view angle',1,89),
                   number(option.get('minimum_caption_width',1.6),'minimum caption width',.5,25),
                   number(option.get('maximum_distance',21),'maximum distance',2,150),
                   number(option.get('seat_eye_height',1.16),'eye height',.6,2.5))


def position(raw):
    if not isinstance(raw,list) or len(raw)!=3:
        raise ContractError('INVALID_VENUE_POINT')
    return tuple(number(value,'coordinate',-130,130) for value in raw)


def shadow(seat, screen, divider):
    ys = abs(screen[1]-seat[1])
    if ys<1e-9:
        return False
    plane = divider.get('y')
    y = number(plane,'divider row',-130,130)
    step = (y-seat[1])/(screen[1]-seat[1])
    if not 0<step<1:
        return False
    projected_h = seat[2] + step*(screen[2]-seat[2])
    projected_x = seat[0] + step*(screen[0]-seat[0])
    left = number(divider.get('left'),'divider left',-130,130)
    right = number(divider.get('right'),'divider right',left,130)
    return left<=projected_x<=right and projected_h<=number(divider.get('height'),'divider height',0,30)


def sightline(layout, plan):
    x,y,z = position(layout.get('seat'))
    chair = (x,y,z+plan.lean)
    screen = position(layout.get('screen'))
    angle = degrees(atan2(abs(screen[0]-x),abs(screen[1]-y)))
    far = hypot(screen[0]-x,screen[1]-y)
    if angle>plan.maximum_angle or far>plan.maximum_distance:
        return None,'CAPTION_VIEW_ANGLE'
    for barrier in sequence(layout.get('dividers',[]),'seating dividers',30):
        if shadow(chair,screen,mapping(barrier,'divider')):
            return None,'CAPTION_OBSTRUCTED'
    width = number(layout.get('width'),'screen width',0,35)
    if width < plan.min_width:
        return None,'CAPTION_SCREEN_TOO_SMALL'
    return (angle,far),''


def track_offer(metadata):
    opens = integer(metadata.get('starts',0),'track activates')
    retired = integer(metadata.get('ends',2**53-1),'track expires')
    title = metadata.get('channel')
    if not isinstance(title,str) or len(title)>=45:
        return None
    if opens>=retired:
        return None
    hall = text(metadata.get('hall','main'),'track hall')
    device = text(metadata.get('device','screen'),'track device')
    handoff = metadata.get('handoff',False)
    if type(handoff) is not bool:
        reject('track handoff','BOOLEAN_REQUIRED')
    return (hall,device),(opens,retired,title,handoff)


def best_path(offers, opens, closes, confirmed):
    chains = [None]*len(offers)
    for index,(start,end,title,_) in enumerate(offers):
        options = [(title,)] if start<=opens else []
        for prior in range(index):
            chain = chains[prior]
            if chain is None:
                continue
            _,reached,_,handoff = offers[prior]
            if reached<start or reached>=end:
                continue
            if confirmed and not handoff:
                continue
            options.append(chain+(title,))
        if options:
            chains[index] = min(options,key=lambda chain:(len(chain),chain))
    covering = [chain for chain,offer in zip(chains,offers) if chain and offer[1]>=closes]
    return min(covering,key=lambda chain:(len(chain),chain)) if covering else None


def committed_channels(raw, viewer, opens, closes):
    groups = {}
    for track in sequence(raw,'subtitle offers',40):
        metadata = mapping(track,'subtitle track')
        if metadata.get('locale') not in (viewer,'any'):
            continue
        offer = track_offer(metadata)
        if offer is None:
            continue
        slot, segment = offer
        groups.setdefault(slot,[]).append(segment)
    if not groups:
        return None,'CAPTION_LANGUAGE_UNAVAILABLE'
    best = None
    cover_found = False
    for (hall,device),offers in groups.items():
        offers.sort()
        if best_path(offers,opens,closes,confirmed=False) is None:
            continue
        cover_found = True
        chain = best_path(offers,opens,closes,confirmed=True)
        if chain is None:
            continue
        candidate = (len(chain),hall,device,chain)
        if best is None or candidate<best:
            best = candidate
    if best is not None:
        _,hall,device,chain = best
        return {'hall':hall,'device':device,'channels':list(chain),'segments':len(chain)},''
    return None,'CAPTION_HANDOFF_UNCONFIRMED' if cover_found else 'CAPTION_COVERAGE_GAP'


def projected_reserve(room, visitor):
    handrails = room.get('wheelchair_positions')
    if handrails is None:
        return None
    vacancies = sequence(handrails,'wheelchair slots',36)
    band = visitor.facets.get('access_section')
    output = []
    for value in vacancies:
        raw = mapping(value,'wheelchair slot')
        if band and raw.get('section')!=band:
            continue
        if raw.get('reserved') is True:
            continue
        station = integer(raw.get('row'),'aisle row',1,100)
        output.append(station)
    return sorted(set(output))


def audio_readiness(hall, visitor):
    device = visitor.facets.get('caption_receiver')
    if device is None:
        return True
    units = mapping(hall.get('receivers',{}),'receiving devices')
    count = integer(units.get(device,0),'available caption receivers',0,250)
    return count>0


def check(row, request, rule, cohort):
    plan = row['attributes'].get('layout')
    if request.facets.get('step_free')=='yes' and row['attributes'].get('step_free') is not True:
        return ItemAssessment.refuse('STEP_FREE_ROUTE_REQUIRED')
    if plan is None:
        return ItemAssessment(.84,{'sightline':'unverified_layout'})
    hall = mapping(plan,'hall layout')
    if not audio_readiness(hall,request):
        return ItemAssessment.refuse('CAPTION_RECEIVER_UNAVAILABLE')
    locale = request.facets.get('subtitle_locale')
    path = None
    if locale:
        path, reason = committed_channels(hall.get('tracks',[]),locale,row['starts'],row['ends'])
        if path is None:
            return ItemAssessment.refuse(reason)
    reserve = projected_reserve(hall,request)
    if request.facets.get('access_section') and not reserve:
        return ItemAssessment.refuse('WHEELCHAIR_SLOT_UNAVAILABLE')
    pair, failure = sightline(hall,rule)
    if failure:
        return ItemAssessment.refuse(failure)
    angle, distance = pair
    details = {'caption_angle':round(angle,2),'screen_distance':round(distance,2),
               'caption_channels':path['channels'] if path else [],'accessible_rows':reserve or []}
    if path:
        details['caption_path'] = {'hall':path['hall'],'device':path['device'],'segments':path['segments']}
    return ItemAssessment(1.2-.22*angle/rule.maximum_angle,details)

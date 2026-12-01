from dataclasses import replace
import copy
import json

from captionspot.subtitle_sightlines.service import assess, validate
from captionspot.sightline_forecast.contracts import Cohort
from captionspot.model import Candidate, Request
from tests.fixture import Base, DATA, QUERY, REGISTRY


CONDITIONS = json.loads((DATA/'operator_checks.json').read_text())


class TestOperations(Base):
    def setUp(self):
        super().setUp()
        self.publish()
        self.snapshot = self.desk.catalog.read()
        row = self.snapshot.rows['first']
        self.first = Candidate('first', row, 1)

    def operation(self, options='accept', entries=None):
        query = Request.parse(QUERY)
        query = replace(query, facets=query.facets | CONDITIONS[options])
        return assess(self.snapshot, query, [self.first] if entries is None else entries, Cohort())

    def test_published_reference_check_yields_witness(self):
        accepted, filtered = self.operation()
        self.assertEqual(filtered,{})
        self.assertEqual(len(accepted),1)
        evidence = [line for line in accepted[0].evidence if line['type']=='operator_check']
        self.assertEqual(len(evidence),1)
        self.assertIn(CONDITIONS['evidence'], evidence[0])

    def test_structured_conflict_excludes_candidate(self):
        accepted, filtered = self.operation('deny')
        self.assertEqual(accepted,[])
        self.assertEqual(filtered,{CONDITIONS['reason']:1})

    def test_repeat_after_process_restart_keeps_business_result(self):
        direct = self.operation()
        self.snapshot = self.restart().catalog.read()
        self.assertEqual(self.operation(), direct)

    def test_empty_operator_batch_is_neutral(self):
        self.assertEqual(self.operation(entries=[]),([],{}))

    def test_operator_check_does_not_mutate_original(self):
        evaluation, _ = self.operation()
        self.assertEqual(self.first.evidence, ())
        self.assertTrue(evaluation[0].evidence)
        self.assertEqual(evaluation[0].row,self.first.row)

    def test_declared_operation_coexists_with_empty_policy(self):
        self.assertIsNotNone(validate({}))
        self.assertIsNotNone(validate(self.snapshot.policy))


def track(starts, ends, channel='主屏字幕', locale='zh', **extra):
    return {'channel':channel, 'locale':locale, 'starts':starts, 'ends':ends, **extra}


class TestCaptionCoverage(Base):
    def setUp(self):
        super().setUp()
        self.publish()
        self.snapshot = self.desk.catalog.read()

    def evaluate(self, tracks, locale='zh'):
        row = copy.deepcopy(self.snapshot.rows['first'])
        row['attributes']['layout']['tracks'] = tracks
        query = Request.parse(dict(QUERY, facets={'subtitle_locale':locale}))
        return assess(self.snapshot, query, [Candidate('first', row, 1)], Cohort())

    def details(self, tracks, locale='zh'):
        accepted, filtered = self.evaluate(tracks, locale)
        self.assertEqual(filtered, {})
        self.assertEqual(len(accepted), 1)
        evidence = [line for line in accepted[0].evidence if line['type']=='operator_check']
        self.assertEqual(len(evidence), 1)
        return accepted[0], evidence[0]

    def test_single_track_covering_to_curtain_commits(self):
        _, evidence = self.details([track(11000, 14700)])
        self.assertEqual(evidence['caption_channels'], ['主屏字幕'])
        self.assertEqual(evidence['caption_path'], {'hall':'main', 'device':'screen', 'segments':1})

    def test_track_dying_after_query_but_before_curtain_is_refused(self):
        # Regression: the query-time track lookup used to recommend this session.
        accepted, filtered = self.evaluate([track(11000, 13000)])
        self.assertEqual(accepted, [])
        self.assertEqual(filtered, {'CAPTION_COVERAGE_GAP':1})

    def test_track_starting_after_opening_is_refused(self):
        accepted, filtered = self.evaluate([track(12000, 14700)])
        self.assertEqual(accepted, [])
        self.assertEqual(filtered, {'CAPTION_COVERAGE_GAP':1})

    def test_mid_show_gap_between_tracks_is_refused(self):
        accepted, filtered = self.evaluate([track(11000, 12500, handoff=True),
                                            track(12600, 14700, channel='下半场')])
        self.assertEqual(accepted, [])
        self.assertEqual(filtered, {'CAPTION_COVERAGE_GAP':1})

    def test_confirmed_splice_commits_whole_show(self):
        _, evidence = self.details([track(11000, 13000, channel='上半场', handoff=True),
                                    track(13000, 14700, channel='下半场')])
        self.assertEqual(evidence['caption_channels'], ['上半场', '下半场'])
        self.assertEqual(evidence['caption_path'], {'hall':'main', 'device':'screen', 'segments':2})

    def test_unconfirmed_splice_is_refused(self):
        accepted, filtered = self.evaluate([track(11000, 13000, channel='上半场'),
                                            track(13000, 14700, channel='下半场')])
        self.assertEqual(accepted, [])
        self.assertEqual(filtered, {'CAPTION_HANDOFF_UNCONFIRMED':1})

    def test_splice_requires_same_device(self):
        accepted, filtered = self.evaluate([track(11000, 13000, channel='上半场', handoff=True),
                                            track(13000, 14700, channel='下半场', device='app')])
        self.assertEqual(accepted, [])
        self.assertEqual(filtered, {'CAPTION_COVERAGE_GAP':1})

    def test_splice_requires_same_hall(self):
        accepted, filtered = self.evaluate([track(11000, 13000, channel='上半场', handoff=True),
                                            track(13000, 14700, channel='下半场', hall='side')])
        self.assertEqual(accepted, [])
        self.assertEqual(filtered, {'CAPTION_COVERAGE_GAP':1})

    def test_overlap_neither_double_counts_nor_boosts(self):
        plain, plain_evidence = self.details([track(11000, 14000, channel='上半场', handoff=True),
                                              track(13500, 14700, channel='下半场')])
        padded, padded_evidence = self.details([track(11000, 14000, channel='上半场', handoff=True),
                                                track(12000, 13500, channel='备份轨'),
                                                track(13500, 14700, channel='下半场')])
        self.assertEqual(plain_evidence['caption_channels'], ['上半场', '下半场'])
        self.assertEqual(padded_evidence['caption_channels'], ['上半场', '下半场'])
        self.assertEqual(padded.score, plain.score)

    def test_single_track_preferred_over_splice(self):
        _, evidence = self.details([track(11000, 14700, channel='全程轨'),
                                    track(11000, 13000, channel='上半场', handoff=True),
                                    track(13000, 14700, channel='下半场')])
        self.assertEqual(evidence['caption_channels'], ['全程轨'])
        self.assertEqual(evidence['caption_path']['segments'], 1)

    def test_locale_mismatch_is_refused(self):
        accepted, filtered = self.evaluate([track(11000, 14700, locale='en')])
        self.assertEqual(accepted, [])
        self.assertEqual(filtered, {'CAPTION_LANGUAGE_UNAVAILABLE':1})

    def test_any_locale_track_serves_viewer(self):
        _, evidence = self.details([track(11000, 14700, locale='any')])
        self.assertEqual(evidence['caption_channels'], ['主屏字幕'])

    def test_unnamed_or_empty_track_is_ignored(self):
        accepted, filtered = self.evaluate([{'locale':'zh', 'starts':11000, 'ends':14700},
                                            track(11000, 11000)])
        self.assertEqual(accepted, [])
        self.assertEqual(filtered, {'CAPTION_LANGUAGE_UNAVAILABLE':1})

    def test_malformed_handoff_is_quarantined(self):
        accepted, filtered = self.evaluate([track(11000, 14700, handoff='yes')])
        self.assertEqual(accepted, [])
        self.assertEqual(filtered, {'INVALID_OPERATION_FIELDS':1})


class TestCaptionReevaluation(Base):
    def setUp(self):
        super().setUp()
        self.registry = copy.deepcopy(REGISTRY)
        self.registry['records'][0]['attributes']['layout']['tracks'] = [
            track(11000, 13000, channel='上半场', handoff=True),
            track(13000, 14700, channel='下半场')]
        self.request = dict(QUERY, request_id='caption-watch', facets={'subtitle_locale':'zh'})
        self.revision = 1

    def correct(self, epoch, tracks):
        self.revision += 1
        revision = copy.deepcopy(self.registry['records'][0])
        revision['revision'] = self.revision
        revision['attributes']['layout']['tracks'] = tracks
        policy = copy.deepcopy(self.registry['policy'])
        policy['guard']['clearances']['release-main']['revision'] = self.revision
        return self.desk.catalog.promote({'expected_epoch':epoch, 'records':[revision], 'policy':policy})

    def keys(self, decision):
        return [item['key'] for item in decision['items']]

    def test_channel_retired_or_rescheduled_reconsiders_queue(self):
        published = self.desk.catalog.promote(self.registry)
        initial = self.desk.find(self.request)
        self.assertIn('first', self.keys(initial))
        shown = next(item for item in initial['items'] if item['key']=='first')
        check = next(line for line in shown['evidence'] if line['type']=='operator_check')
        self.assertEqual(check['caption_path']['segments'], 2)
        self.assertEqual(self.desk.find(self.request)['items'], initial['items'])

        retired = self.correct(published['epoch'], [track(11000, 13000, channel='上半场', handoff=True)])
        retried = self.desk.find(self.request)
        self.assertGreater(retried['epoch'], initial['epoch'])
        self.assertNotIn('first', self.keys(retried))
        self.assertEqual(retried['filtered'].get('CAPTION_COVERAGE_GAP'), 1)

        restored = self.correct(retired['epoch'], [track(11000, 13000, channel='上半场', handoff=True),
                                                   track(13000, 14700, channel='下半场')])
        recovered = self.desk.find(self.request)
        self.assertGreater(recovered['epoch'], retried['epoch'])
        self.assertIn('first', self.keys(recovered))

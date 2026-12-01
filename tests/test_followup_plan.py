from pathlib import Path
from tempfile import TemporaryDirectory

from seedpass.domain import FollowUp, GrowerIdentity
from seedpass.engine import SeedDesk
from tests.runtime_data import CaseData


def passport(key, label, crop, baseline, use='spring-nursery', text=None):
    return {
        'id': key, 'label': label, 'group': 'grain', 'text': text or f'{label} early lines.', 'tags': [],
        'roles': ['grower'], 'begin': 9600, 'until': 21600, 'updated': 9950,
        'meta': {'crop': crop, 'origin': key, 'lot': key, 'viability_until': 16500, 'grams': 500,
                 'distribution': 'local-grower', 'baseline': baseline, 'permitted_use': [use]},
    }


def follow(turn, text, context):
    return {'text': text, 'context': context, 'session': 'line', 'turn': turn, 'limit': 5}


class FollowUpDesk(CaseData):
    """A desk whose catalogue states the crop of each accession."""

    def setUp(self):
        super().setUp()
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        clock = self.demo['clock']
        self.session = SeedDesk(Path(scratch.name) / 'follow.sqlite', lambda: clock)
        self.session.seed({
            'actor': self.demo['actor'], 'roles': ['grower'], 'clock': clock, 'effective': self.demo['effective'],
            'initial': {
                'records': [passport('millet-1', 'Spring millet passport', 'millet', 1.0),
                            passport('wheat-1', 'Winter wheat passport', 'wheat', 1.0),
                            passport('bean-1', 'Flatland bean passport', 'bean', 6.0,
                                     text='Flatland bean is lodging resistant and early.')],
                'rules': [], 'holds': [], 'signals': [], 'exposures': [], 'campaigns': [], 'config': {},
            },
        })
        self.grower = GrowerIdentity(self.demo['actor'], frozenset({'grower'}), True)

    def ask(self, turn, text, **context):
        base = {'window': [12000, 15000], 'grams': 50, 'accept_licenses': ['local-grower'],
                'purpose': 'spring-nursery'}
        base.update(context)
        return self.session.decide({'text': text, 'context': base, 'session': 'line', 'turn': turn, 'limit': 5},
                                   self.grower)

    @staticmethod
    def ids(reply):
        return [item['id'] for item in reply['items']]

    def test_sparse_refinement_keeps_prior_crop(self):
        self.assertEqual(self.ids(self.ask(1, 'millet spring')), ['millet-1'])
        refined = self.ask(2, 'early')
        self.assertEqual(refined['plan']['crop'], 'millet')
        self.assertEqual(self.ids(refined), ['millet-1'])
        self.assertEqual(refined['plan']['purpose'], 'spring-nursery')

    def test_new_crop_updates_plan_and_drops_old_bonus(self):
        self.ask(1, 'millet spring')
        switched = self.ask(2, 'switch to wheat')
        self.assertEqual(switched['plan']['crop'], 'wheat')
        self.assertFalse(switched['plan']['carried'])
        self.assertEqual(self.ids(switched), ['wheat-1'])
        self.assertNotIn('millet-1', self.ids(switched))

    def test_soft_replacement_lets_stronger_crop_compete(self):
        self.ask(1, 'millet spring')
        soft = self.ask(2, 'a lodging-resistant one instead')
        self.assertEqual(soft['plan']['crop'], 'millet')
        self.assertFalse(soft['plan']['strict'])
        self.assertEqual(self.ids(soft)[0], 'bean-1')
        self.assertIn('millet-1', self.ids(soft))

    def test_same_crop_restated_keeps_bonus(self):
        self.ask(1, 'millet spring')
        again = self.ask(2, 'millet spring')
        self.assertTrue(again['plan']['carried'])
        self.assertEqual(self.ids(again), ['millet-1'])

    def test_retry_keeps_receipt_and_confirmed_intent(self):
        first = self.ask(1, 'millet spring')
        self.ask(2, 'switch to wheat')
        retried = self.ask(1, 'millet spring')
        self.assertEqual(retried['receipt'], first['receipt'])
        following = self.ask(3, 'early')
        self.assertEqual(following['plan']['crop'], 'wheat')

    def test_explicit_crop_field_updates_the_plan(self):
        self.ask(1, 'millet spring')
        switched = self.ask(2, 'early lines', crop='wheat')
        self.assertEqual(switched['plan']['crop'], 'wheat')
        self.assertFalse(switched['plan']['carried'])
        self.assertEqual(self.ids(switched), ['wheat-1'])

    def test_replacement_text_without_crop_change_keeps_plan_softly(self):
        self.ask(1, 'millet spring')
        soft = self.ask(2, 'switch to a stronger one')
        self.assertEqual(soft['plan']['crop'], 'millet')
        self.assertFalse(soft['plan']['strict'])

    def test_modified_retry_does_not_clobber_new_intent(self):
        self.ask(1, 'millet spring')
        self.ask(2, 'switch to wheat')
        # A changed turn-1 ticket still maps to turn 1, so it must not win over turn 2.
        self.ask(1, 'millet spring again')
        following = self.ask(3, 'early')
        self.assertEqual(following['plan']['crop'], 'wheat')

    def test_purpose_carries_when_not_restated(self):
        first = self.session.decide(follow(1, 'millet spring', {
            'window': [12000, 15000], 'grams': 50, 'accept_licenses': ['local-grower'],
            'purpose': 'spring-nursery'}), self.grower)
        self.assertEqual(first['plan']['purpose'], 'spring-nursery')
        refined = self.session.decide(follow(2, 'early', {
            'window': [12000, 15000], 'grams': 50, 'accept_licenses': ['local-grower']}), self.grower)
        self.assertEqual(refined['plan']['purpose'], 'spring-nursery')
        self.assertEqual(self.ids(refined), ['millet-1'])

    def test_unstocked_switch_empties_old_plan_without_fallback(self):
        self.ask(1, 'millet spring')
        switched = self.ask(2, 'switch to sorghum')
        self.assertEqual(switched['plan']['crop'], 'sorghum')
        self.assertFalse(switched['plan']['carried'])
        self.assertEqual(switched['status'], 'manual-review')
        self.assertEqual(self.ids(switched), [])
        self.assertEqual(switched['exclusions'].get('crop-mismatch'), 3)

    def test_soft_replacement_does_not_require_the_prior_crop(self):
        first = self.ask(1, 'millet spring')
        soft = self.ask(2, 'a lodging-resistant one instead')
        self.assertEqual(soft['plan']['crop'], first['plan']['crop'])
        self.assertFalse(soft['plan']['strict'])
        self.assertIn('bean-1', self.ids(soft))


class TestFollowUpContract(CaseData):
    def test_anchor_round_trip_keeps_plan(self):
        plan = FollowUp('millet', 'spring-nursery', ('millet',))
        self.assertEqual(FollowUp.decode(plan.encode()), plan)
        self.assertEqual(FollowUp.decode(''), FollowUp())
        self.assertEqual(FollowUp.decode('not json'), FollowUp())
        self.assertEqual(FollowUp.decode('{"crop": 5}'), FollowUp())

    def test_missing_anchor_is_an_empty_plan(self):
        self.assertEqual(FollowUp.decode(None).encode(), '')

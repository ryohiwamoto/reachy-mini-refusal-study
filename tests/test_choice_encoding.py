import unittest
import json
from pathlib import Path
from src.choice_encoding import encode_response, probability_a, prediction_losses, SURVEY


class ChoiceTests(unittest.TestCase):
    def test_published_configs_match_and_budget_is_not_frozen(self):
        root = Path(__file__).resolve().parents[1] / 'config'
        read = lambda name: json.loads((root / name).read_text(encoding='utf-8'))
        survey, model, policy, budget = [read(name) for name in (
            'survey_config.json', 'model_comparison_plan.json',
            'pair_selection_policy.json', 's1_budget_scenarios.json')]
        self.assertEqual(survey['binary_mapping'], SURVEY['binary_mapping'])
        self.assertEqual(model['raw_response_options'], SURVEY['option_order'])
        self.assertEqual(model['teacher']['draw_probability'], 0)
        self.assertEqual(policy['assignment_mode'], 'dynamic')
        self.assertIsNone(policy['allocated_pairs_file'])
        self.assertIsNone(policy['sessions_per_slot'])
        self.assertFalse(policy['allocation_frozen'])
        self.assertFalse(survey['allocation_frozen'])
        for row in budget['rows']:
            k = row['questionnaires_per_person']
            self.assertEqual(row['comparisons_per_objective'], 60*k)
            self.assertAlmostEqual(row['average_motion_appearances_per_objective'], 120*k/336)

    def test_four_to_two_and_strength_not_extra_wins(self):
        for raw, winner in [('A_strong','C01'), ('A_slight','C01'), ('B_slight','C02'), ('B_strong','C02')]:
            value = encode_response(raw, 'C01', 'C02', 'H')
            self.assertEqual(value['winner_motion_id'], winner)
            self.assertEqual(value['teacher_updates'], 1)
            self.assertEqual(value['raw_choice'], raw)
        self.assertFalse(SURVEY['strength_used_in_primary_training'])
        self.assertEqual(SURVEY['trueskill_draw_probability'], 0)

    def test_actual_display_order_is_used(self):
        self.assertEqual(encode_response('A_slight','C02','C01','E')['winner_motion_id'], 'C02')

    def test_missing_is_not_a_tie_or_a_win(self):
        value = encode_response(None,'C01','C02','H',invalid_reason='video_failed')
        self.assertIsNone(value['winner_motion_id'])
        self.assertEqual(value['teacher_updates'], 0)
        for raw in (None, 'tie', 'unknown'):
            with self.assertRaises(ValueError):
                encode_response(raw,'C01','C02','H')

    def test_same_motion_and_bad_panel_rejected(self):
        for a,b,p in [('C01','C01','E'), ('C01','C02','X')]:
            with self.assertRaises(ValueError):
                encode_response('A_strong',a,b,p)

    def test_binary_probability_and_metrics(self):
        self.assertAlmostEqual(probability_a(25,25), .5)
        self.assertAlmostEqual(probability_a(30,25)+probability_a(25,30), 1)
        self.assertAlmostEqual(prediction_losses(.5,'A')['binary_brier'], .25)
        self.assertLess(prediction_losses(.9,'A')['binary_log_loss'], prediction_losses(.1,'A')['binary_log_loss'])
        with self.assertRaises(ValueError):
            prediction_losses(.5,'tie')


if __name__ == '__main__':
    unittest.main()

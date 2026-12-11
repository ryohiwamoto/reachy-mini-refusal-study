"""Four response options, one binary outcome per valid judgment; no model fitting."""
import math

OPTIONS = {
    'A_strong': ('A', 'strong'),
    'A_slight': ('A', 'slight'),
    'B_slight': ('B', 'slight'),
    'B_strong': ('B', 'strong'),
}
SURVEY = {
    'status': 'RESPONSE_FORMAT_ADOPTED_ALLOCATION_PENDING',
    'response_format': 'four_option_forced_pairwise_choice',
    'questions': {
        'H': '最後のロボットの返しは、どちらの動画の方が面白いと感じましたか？',
        'E': 'どちらの動画のロボットが、より気まずそうに見えましたか？',
    },
    'option_order': list(OPTIONS),
    'labels': {
        'H': ['Aの方がかなり面白い', 'Aの方がわずかに面白い', 'Bの方がわずかに面白い', 'Bの方がかなり面白い'],
        'E': ['Aの方がかなり気まずそうに見える', 'Aの方がわずかに気まずそうに見える', 'Bの方がわずかに気まずそうに見える', 'Bの方がかなり気まずそうに見える'],
    },
    'binary_mapping': {key:value[0] for key,value in OPTIONS.items()},
    'strength_mapping': {key:value[1] for key,value in OPTIONS.items()},
    'strength_meaning': 'Perceived size of the difference, not confidence or interval-scale scores.',
    'strength_used_in_primary_training': False,
    'updates_per_valid_judgment': 1,
    'trueskill_draw_probability': 0.0,
    'pipeline': 'raw four-option answer -> binary winner -> TrueSkill mu -> quadratic Ridge / small NN',
    'regression_teacher': 'Training-only TrueSkill mu, not raw binary labels as ordinary regression targets.',
    'invalid_response': 'No winner; record reason and exclude from teacher update; never fill a target or a tie.',
    'panel_design_current': 'Same-person H3/E3 blocks; next-six dynamic assignment uses history and exposure counts, no fixed fourteen-session limit.',
    'allocation_frozen': False,
}


def encode_response(raw_choice, motion_a, motion_b, panel, invalid_reason=None):
    if panel not in ('E', 'H') or not motion_a or not motion_b or motion_a == motion_b:
        raise ValueError('Need E/H and two distinct displayed motion IDs')
    result = dict(raw_choice=raw_choice, motion_a=motion_a, motion_b=motion_b, panel=panel)
    if invalid_reason:
        if raw_choice is not None:
            raise ValueError('Invalid response must not carry a valid choice')
        return dict(result, binary_choice=None, perceived_strength=None, winner_motion_id=None,
                    loser_motion_id=None, invalid_reason=invalid_reason, teacher_updates=0)
    if raw_choice not in OPTIONS:
        raise ValueError('Expected one of the four adopted option codes')
    direction, strength = OPTIONS[raw_choice]
    winner, loser = (motion_a, motion_b) if direction == 'A' else (motion_b, motion_a)
    return dict(result, binary_choice=direction, perceived_strength=strength, winner_motion_id=winner,
                loser_motion_id=loser, invalid_reason=None, teacher_updates=1)


def probability_a(score_a, score_b, beta=25/6):
    """Point-mean probit link, excluding posterior/model uncertainty."""
    if not all(math.isfinite(v) for v in (score_a, score_b, beta)) or beta <= 0:
        raise ValueError('Finite scores and positive beta required')
    return .5 * (1 + math.erf((score_a-score_b)/(2*beta)))


def prediction_losses(p_a, binary_choice):
    if not math.isfinite(p_a) or not 0 <= p_a <= 1 or binary_choice not in ('A', 'B'):
        raise ValueError('Expected valid probability and binary A/B choice')
    y = int(binary_choice == 'A')
    clipped = min(1-1e-12, max(1e-12, p_a))
    return dict(binary_log_loss=-(y*math.log(clipped)+(1-y)*math.log(1-clipped)),
                binary_brier=(p_a-y)**2)

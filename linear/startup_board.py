"""Opt-in reconstruction from an injected scoped reader; never wired to offline startup."""

from copy import deepcopy
from dataclasses import dataclass, field

from factory_board import require, uid
from linear_agent_worker import WorkerError


TERMINAL = frozenset({'Done', 'Canceled', 'Duplicate'})


@dataclass
class Reconstruction:
    scope: dict
    board_status: str = 'unknown'
    goal_status: str = 'unknown'
    milestones: tuple | None = None
    open_issues: tuple | None = None
    # Private source material is not a printable startup summary or authorization.
    cards: dict | None = field(default=None, repr=False)
    latest_context: dict | None = field(default=None, repr=False)
    unresolved: dict | None = field(default=None, repr=False)
    local_status: str = 'unknown'
    local_states: dict | None = None
    comparison: str = 'unknown; no identity mapping between Linear and the local queue'
    handoffs: str = 'unknown; comments are context only'
    decisions: str = 'unknown; comments are context only'


def reconstruct(scope, *, board=None, local_snapshot=None):
    """Read an explicitly supplied Board-compatible reader and immutable local snapshot.

    The caller supplies configured UUIDs, not a bridge/config path. No reader is
    constructed here, so the default performs no network, subprocess or state IO.
    Cards and latest_context contain private material; do not print them. Comments
    are chronological context from Board.read(), never permission or typed evidence
    of an accepted decision/handoff. Missing sources remain unknown.
    """
    configured = {key: uid(scope[key]) for key in ('workspace', 'team', 'project', 'goal')}
    result = Reconstruction(configured)
    if local_snapshot is not None and local_snapshot.token is not None and not local_snapshot.message:
        # LocalData already verifies the durable queue; retain only aggregate states.
        states = {}
        try:
            for row in local_snapshot.rows:
                state = row['state']
                require(isinstance(state, str))
                states[state] = states.get(state, 0) + 1
        except (KeyError, TypeError, ValueError, WorkerError):
            pass
        else:
            result.local_status, result.local_states = 'observed', states
    if board is None:
        return result
    try:
        # Do not even call an injected reader for a differently configured board.
        require(all(uid(getattr(board, key)) == configured[key]
                    for key in ('workspace', 'team', 'project')))
        cards = deepcopy(board.read())
        require(isinstance(cards, dict))
        milestones = tuple(uid(value) for value in board.milestones)
        context, unresolved, opened = {}, {}, []
        for identifier, card in cards.items():
            require(uid(identifier) == uid(card['id']))
            require(isinstance(card['state'], str) and isinstance(card['comments'], list))
            require(all(isinstance(body, str) for body in card['comments']))
            context[identifier] = card['comments'][-1] if card['comments'] else None
            if card['state'] not in TERMINAL:
                opened.append(identifier)
                waiting = {}
                for blocker in card['blockers']:
                    uid(blocker)
                    state = cards.get(blocker, {}).get('state')
                    if state != 'Done':
                        waiting[blocker] = state  # None means unobserved, not resolved.
                if waiting:
                    unresolved[identifier] = waiting
        result.board_status = 'observed'
        result.goal_status = 'observed' if configured['goal'] in cards else 'unknown'
        result.cards, result.milestones = cards, milestones
        result.latest_context, result.unresolved = context, unresolved
        result.open_issues = tuple(opened)
    except Exception:
        # Discard partial pages and stale reader attributes. Never expose errors.
        return result
    return result

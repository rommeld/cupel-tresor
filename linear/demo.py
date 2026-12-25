"""Run the real factory scheduler with an in-memory board and scripted workers."""

import asyncio
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import uuid

from factory import Shift
from factory_claims import Claims
from linear_agent import Store
from linear_agent_worker import WorkerError


class DemoBoard:
    def __init__(self):
        self.milestones = [str(uuid.uuid4())]
        self.cards = {}
        self.messages = {}

    def add(self, name, blockers=(), description='Check color'):
        key = str(uuid.uuid4())
        self.cards[key] = dict(id=key, identifier=name, state='Todo', title=name, description=description,
                               priority=2, milestone=self.milestones[0], parent=None, blockers=list(blockers),
                               comments=[], assignee=None, delegate=None)
        return key

    def read(self):
        return deepcopy(self.cards)

    def comment(self, issue, body, key):
        if key not in self.messages:
            self.messages[key] = body
            self.cards[issue]['comments'].append(body)

    def transition(self, issue, expected, state):
        if self.cards[issue]['state'] != expected:
            raise WorkerError('state changed')
        self.cards[issue]['state'] = state

    def block(self, issue, blocker):
        self.cards[issue]['blockers'].append(blocker)

    def create(self, issue, **fields):
        self.cards[issue] = dict(id=issue, identifier='NEW', state='Backlog', blockers=[], comments=[],
                                 assignee=None, delegate=None, **fields)


class DemoCrew:
    repos = {'demo/night-sky': {}}

    def __init__(self, board):
        self.board = board
        self.pair = asyncio.Barrier(2)

    def revision(self, repo):
        return 'demo'

    async def run(self, event, repo, revision, session, remember, cancelled):
        card = self.board.cards[event['issue']]
        print(f"  {card['identifier']}   {card['description']}")
        # The first two workers must overlap before either can finish.
        if not card['blockers']:
            await asyncio.wait_for(self.pair.wait(), 5)
        return json.dumps(dict(version=1, outcome='completed', evidence='Fixture check passed.')), None


async def demo():
    print('NIGHT SKY  /  Offline demo • simulated workers and reviews')
    board = DemoBoard()
    goal = board.add('SKY-0', description='Publish a sky map')
    stars = board.add('SKY-1', description='Check the star catalog')
    board.cards[stars]['priority'] = 1
    legend = board.add('SKY-2', description='Check the map legend')
    combined = board.add('SKY-3', [stars, legend], 'Check the combined sky map')
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        claims = Claims(Store(root / 'demo.db'), 'night-sky')
        shift = Shift(board, claims, DemoCrew(board), root, dict(goal=goal, repository='demo/night-sky',
                      tasks={stars: ['stars'], legend: ['legend'], combined: ['map']}, workers=2, turn_limit=3))
        print('\n1. Grandmaster dispatches independent checks')
        print((await shift.run()).replace('**', '').replace('\n\n', '\n'))
        print('\n2. A human accepts both checks. The final task can start.')
        for issue in (stars, legend):
            board.transition(issue, 'In Review', 'Done')
        print((await shift.run()).replace('**', '').replace('\n\n', '\n'))
        if board.cards[combined]['state'] != 'In Review':
            raise RuntimeError('The final task did not reach review.')


if __name__ == '__main__':
    asyncio.run(demo())

import json
import unittest

from factory_outcome import context_json, parse


PEER = '00000000-0000-0000-0000-000000000001'
PEERS = {PEER: 'LAB-1'}
COMPLETE = {'version': 1, 'outcome': 'completed', 'evidence': 'Fixture passed.'}


class WorkerOutcomeTest(unittest.TestCase):
    def test_outcome_variants(self):
        for result in (
            COMPLETE | {name: ['Fixture note'] for name in ('findings', 'decisions', 'checks', 'risks', 'constraints')},
            dict(version=1, outcome='blocked', reason='Waiting.'),
            dict(version=1, outcome='blocked', reason='Waiting.', peer=PEER),
            dict(version=1, outcome='clarification_required', question='Which fixture?'),
            dict(version=1, outcome='failed', reason='Tool failed.'),
            dict(version=1, outcome='verification_failed', reason='Check failed.'),
        ):
            with self.subTest(outcome=result['outcome']):
                self.assertEqual(parse(json.dumps(result), PEERS), result)

    def test_rejects_malformed_and_wrong_schema(self):
        for answer in (
            None, '', '[]', '{}', '```json\n{}\n```', '{"version":1,"version":1}',
            json.dumps(COMPLETE) + ' {}', '[' * 2000,
        ):
            with self.subTest(answer=answer), self.assertRaises(ValueError):
                parse(answer, PEERS)
        for result in (
            COMPLETE | {'version': True}, COMPLETE | {'version': 1.0}, COMPLETE | {'version': 2},
            COMPLETE | {'outcome': []}, COMPLETE | {'outcome': 'unknown'},
            COMPLETE | {'evidence': ' \t'}, COMPLETE | {'evidence': '\ud800'},
            COMPLETE | {'evidence': None}, COMPLETE | {'reason': 'Wrong variant'},
            COMPLETE | {'peer': PEER}, COMPLETE | {'checks': []}, COMPLETE | {'checks': 'passed'},
            COMPLETE | {'checks': ['good', {}]}, COMPLETE | {'risks': [' ']},
            COMPLETE | {'checks': ['same', 'same']},
            {'version': 1, 'outcome': 'completed'}, {'version': 1, 'outcome': 'clarification_required'},
            *[dict(version=1, outcome='blocked', reason='Wait', peer=peer)
              for peer in ('LAB-1', 'unknown', '', None, [])],
        ):
            with self.subTest(result=result), self.assertRaises(ValueError):
                parse(json.dumps(result), PEERS)


class WorkerContextTest(unittest.TestCase):
    def test_preserves_provenance_and_recent_whole_comments(self):
        card = dict(id='task', title='Check the fixture', description='Inspect',
                    comments=['Early comment', 'Task correction'], assignee='fixture-person')
        result = COMPLETE | {'findings': ['Specific finding']}
        prereq = dict(issue=PEER, revision='base', run='prior-run', result=result,
                      comments=['"\n' * 12000, 'First correction', 'Second correction'])
        answer = context_json(card, ['src'], PEERS, [prereq])
        self.assertLessEqual(len(answer), 24000)
        self.assertEqual(json.loads(answer), dict(
            card=dict(id='task', title='Check the fixture', description='Inspect', comments=card['comments']),
            paths=['src'], peers=PEERS, history_omitted=True,
            prerequisites=[prereq | {'comments': ['First correction', 'Second correction']}],
        ))
        self.assertEqual(len(prereq['comments']), 3)

    def test_exact_budget_and_mandatory_overflow(self):
        card = dict(title='Task', description='', comments=['Recent correction'])
        prereq = dict(issue=PEER, revision='base', run='prior-run', result=COMPLETE, comments=[])

        base = len(context_json(card, [], PEERS, [prereq]))
        card['description'] = 'é' * (24000 - base)
        answer = context_json(card, [], PEERS, [prereq])
        self.assertEqual(len(answer), 24000)
        self.assertFalse(json.loads(answer)['history_omitted'])

        card['description'] += 'é'
        bounded = json.loads(context_json(card, [], PEERS, [prereq]))
        self.assertTrue(bounded['history_omitted'])
        self.assertEqual(bounded['card']['comments'], [])
        self.assertEqual(bounded['card']['description'], card['description'])

        prereq['result'] = COMPLETE | {'evidence': 'x' * 24000}
        with self.assertRaisesRegex(ValueError, 'Mandatory'):
            context_json(card, [], PEERS, [prereq])

    def test_peer_question_is_complete_and_an_oversized_comment_cannot_hide_a_resolution(self):
        card = dict(id='task', comments=[])
        request = dict(issue='dependent', run='fixture-run', question='Which mode?')
        prerequisite = dict(issue=PEER, revision='base', run='prior-run', result=COMPLETE,
                            comments=['Use fixture mode.', 'x' * 24000])
        context = json.loads(context_json(card, [], PEERS, [prerequisite], peer_requests=[request]))
        self.assertEqual(context['peer_requests'], [request])
        self.assertEqual(context['prerequisites'][0]['comments'], ['Use fixture mode.'])
        self.assertTrue(context['history_omitted'])
        with self.assertRaisesRegex(ValueError, 'Mandatory'):
            context_json(card, [], PEERS, [], peer_requests=[request | {'question': 'x' * 24000}])

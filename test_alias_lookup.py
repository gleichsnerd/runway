"""The alias leaf emits only its exact correlated native tuple."""
from unittest import TestCase

from rc6_alias_adapter import match_reply


class AliasReply(TestCase):
    def test_exact_tuple_keeps_scope_correlation(self):
        ref, generation = 'a' * 32, 'b' * 32
        self.assertEqual(match_reply(('LUM-1', 'a', '/native/a'), ref, generation, 7), {
            'alias': {'state': 'match', 'alias': 'LUM-1', 'native_id': 'a', 'link': '/native/a'},
            'ref': ref, 'generation': generation, 'epoch': 7,
        })

"""Deterministic one-snapshot resource accounting for handoff advice only."""
import re


def check(valid):
    if not valid:
        raise ValueError('invalid resource inventory')


def reference(value):
    check(type(value) is str and re.fullmatch('[a-z0-9_-]{1,64}', value))


def amounts(values):
    check(type(values) is dict and 0 < len(values) <= 16)
    for key, count in values.items():
        reference(key)
        check(type(count) is int and 0 < count <= 2**31 - 1)


class Plan:
    """Consume existing claims before proposals. Never mutate the supplied inventory."""

    def __init__(self, snapshot, occupied):
        limits = snapshot['policy']['limits']
        amounts(limits)
        check('slots' in limits)
        self.left = dict(limits)
        self.slots = self.left.pop('slots')
        check(self.left)
        self.locks = {}
        inventory = snapshot['portfolio']
        check(type(inventory) is dict and set(inventory) == {'as_of', 'complete', 'claims', 'active'})
        check(inventory['complete'] is True and type(inventory['as_of']) is int
              and inventory['as_of'] == snapshot['now'])
        self.claims, active = inventory['claims'], inventory['active']
        check(type(self.claims) is dict and type(active) is dict and len(active) <= 256)
        check(set(self.claims) == {s['key'] for s in snapshot['steps']})
        check(not set(active).intersection(self.claims))
        contexts = set()
        for key, claim in (active | self.claims).items():
            reference(key)
            check(type(claim) is dict and set(claim) == {'context', 'resources', 'cost'})
            reference(claim['context'])
            check(claim['context'] not in contexts)
            contexts.add(claim['context'])
            resources = claim['resources']
            check(type(resources) is dict and 0 < len(resources) <= 64)
            for resource, mode in resources.items():
                reference(resource)
                check(mode in ('read', 'write'))
            amounts(claim['cost'])
            check(claim['cost'].keys() == self.left.keys())
        for claim in [*active.values(), *(self.claims[k] for k in sorted(occupied))]:
            # Existing oversubscription or incompatible ownership is not a safe snapshot.
            check(self.reserve(claim) is None)

    def reserve(self, claim):
        if not self.slots:
            return 'slots'
        if any(n > self.left[k] for k, n in claim['cost'].items()):
            return 'budget'
        for key, mode in claim['resources'].items():
            if key in self.locks and 'write' in (self.locks[key], mode):
                return 'resource'
        self.slots -= 1
        for key, n in claim['cost'].items():
            self.left[key] -= n
        self.locks.update(claim['resources'])
        return None

    def consider(self, key, action):
        claim = self.claims[key]
        reason = 'capacity' if action == 'wait' else None
        if action in ('link', 'decide'):
            reason = self.reserve(claim)
        return ('wait' if reason else action), dict(context=claim['context'], constraint=reason)

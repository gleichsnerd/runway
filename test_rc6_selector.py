"""Synthetic replays for the isolated RC6 selector; no host or board access."""

import unittest

import rc6_selector


class SelectorTests(unittest.TestCase):
    def setUp(self):
        self.api = rc6_selector
        self.now = 100
        self.selector = self.api.Selector(lambda: self.now)
        self.x = self.api.Scope('profile-a', 'project-x', 'board-x')
        self.y = self.api.Scope('profile-a', 'project-y', 'board-y')
        self.z = self.api.Scope('profile-b', 'project-z', 'board-z')
        self.enrolled = (
            self.api.Enrollment(self.x, 'Private X', 'observe-only'),
            self.api.Enrollment(self.y, 'Private Y', 'managed'),
        )

    def snapshot(self, **changes):
        fields = dict(profile='profile-a', complete=True, issued_at=self.now,
                      expires_at=self.now + 10, enrolled=self.enrolled,
                      readable=(self.x, self.y))
        return self.api.Snapshot(**(fields | changes))

    def test_portfolio_lists_only_eligible_projects_with_opaque_refs(self):
        ticket = self.selector.activate('profile-a')
        self.assertEqual(vars(self.selector.view()), {'status': 'pending'})
        unenrolled = self.api.Scope('profile-a', 'project-other', 'board-other')
        self.assertTrue(self.selector.complete(ticket, self.snapshot(readable=(self.x, unenrolled))))
        view = self.selector.view()
        self.assertEqual(view.status, 'portfolio')
        self.assertIsNone(view.selected)
        self.assertEqual([(o.title, o.mode) for o in view.options], [('Private X', 'observe-only')])
        for hidden in ('profile-a', 'project-x', 'board-x', 'other', 'Private Y'):
            self.assertNotIn(hidden, repr(view))
        self.assertNotEqual(view.portfolio_ref, view.options[0].ref)

    def assert_neutral(self, status='unavailable'):
        # Exact output, not just a visible label: no options, links, zero count,
        # profile/board/project IDs, titles or previously selected content.
        self.assertEqual(vars(self.selector.view()), {'status': status})

    def open_a(self):
        self.assertTrue(self.selector.complete(self.selector.activate('profile-a'), self.snapshot()))
        return self.selector.view()

    def choose_x(self):
        view = self.open_a()
        request = self.selector.select(view.options[0].ref)
        self.assert_neutral('pending')
        self.assertTrue(self.selector.complete(request, self.snapshot()))
        return self.selector.view()

    def test_project_switch_requires_fresh_check_and_only_labels_mode(self):
        view = self.choose_x()
        self.assertEqual(view.status, 'project')
        self.assertEqual(view.selected.title, 'Private X')
        request = self.selector.select(view.options[1].ref)
        self.assert_neutral('pending')
        self.assertTrue(self.selector.complete(request, self.snapshot()))
        view = self.selector.view()
        self.assertEqual(view.status, 'project')
        self.assertEqual((view.selected.title, view.selected.mode), ('Private Y', 'managed'))
        self.assertEqual(vars(view.selected).keys(), {'ref', 'title', 'mode'})
        self.assertTrue(self.selector.complete(self.selector.select(view.portfolio_ref), self.snapshot()))
        self.assertEqual(self.selector.view().status, 'portfolio')

    def test_recall_is_profile_local_and_starts_neutral(self):
        self.choose_x()
        request = self.selector.activate('profile-b')
        self.assert_neutral('pending')
        b_row = self.api.Enrollment(self.z, 'Private Z', 'managed')
        self.assertTrue(self.selector.complete(request, self.snapshot(
            profile='profile-b', enrolled=(b_row,), readable=(self.z,))))
        self.assertEqual(self.selector.view().status, 'portfolio')
        self.assertEqual([o.title for o in self.selector.view().options], ['Private Z'])
        request = self.selector.activate('profile-a')
        self.assert_neutral('pending')
        self.assertTrue(self.selector.complete(request, self.snapshot()))
        self.assertEqual(self.selector.view().selected.title, 'Private X')

    def test_incoherent_or_missing_evidence_never_emits_a_partial_portfolio(self):
        wrong_board = self.api.Scope('profile-a', 'project-x', 'board-wrong')
        wrong_project = self.api.Scope('profile-a', 'project-wrong', 'board-x')
        row = self.enrolled[0]
        for label, evidence in (
            ('missing', None),
            ('client assertion', vars(self.snapshot())),
            ('incomplete', self.snapshot(complete=False)),
            ('missing inventory', self.snapshot(readable=None)),
            ('wrong profile', self.snapshot(profile='profile-b')),
            ('foreign row', self.snapshot(readable=(self.x, self.y, self.z))),
            ('wrong board', self.snapshot(readable=(wrong_board, self.y))),
            ('wrong project', self.snapshot(readable=(wrong_project, self.y))),
            ('unknown mode', self.snapshot(enrolled=(
                self.api.Enrollment(row.scope, row.title, 'administrator'), self.enrolled[1]))),
            ('duplicate scope with conflicting mode', self.snapshot(enrolled=(
                *self.enrolled, self.api.Enrollment(row.scope, row.title, 'managed')))),
        ):
            with self.subTest(label=label):
                self.choose_x()
                request = self.selector.refresh()
                self.assert_neutral('pending')
                self.assertFalse(self.selector.complete(request, evidence))
                self.assert_neutral()

    def test_expiry_rejects_evidence_and_removes_already_published_options(self):
        view = self.choose_x()
        self.now += 10
        self.assert_neutral()
        self.assertIsNone(self.selector.select(view.portfolio_ref))
        for changes in ({'issued_at': self.now - 1}, {'issued_at': self.now + 1},
                        {'expires_at': self.now}):
            with self.subTest(changes=changes):
                request = self.selector.refresh()
                self.assertFalse(self.selector.complete(request, self.snapshot(**changes)))
                self.assert_neutral()
        self.assertTrue(self.selector.complete(self.selector.refresh(), self.snapshot()))
        self.assertEqual(self.selector.view().selected.title, 'Private X')

    def test_removed_or_unreadable_selection_recovers_only_to_verified_portfolio(self):
        for changes in (dict(enrolled=(self.enrolled[1],)), dict(readable=(self.y,))):
            with self.subTest(changes=changes):
                view = self.choose_x()
                request = self.selector.select(view.selected.ref)
                self.assertFalse(self.selector.complete(request, self.snapshot(**changes)))
                self.assert_neutral()
                self.assertTrue(self.selector.complete(self.selector.refresh(), self.snapshot(**changes)))
                view = self.selector.view()
                self.assertEqual(view.status, 'portfolio')
                self.assertEqual([o.title for o in view.options], ['Private Y'])
                self.assertIsNone(view.selected)
                self.assertTrue(self.selector.complete(self.selector.refresh(), self.snapshot()))
                self.assertEqual(self.selector.view().status, 'portfolio')

    def test_coherent_rebinding_does_not_reuse_old_project_choice(self):
        view = self.choose_x()
        remapped = self.api.Scope('profile-a', 'project-x', 'board-new')
        evidence = self.snapshot(readable=(remapped, self.y), enrolled=(
            self.api.Enrollment(remapped, 'New board label', 'observe-only'), self.enrolled[1]))
        self.assertFalse(self.selector.complete(self.selector.select(view.selected.ref), evidence))
        self.assert_neutral()
        request = self.selector.activate('profile-a')
        self.assertTrue(self.selector.complete(request, evidence))
        self.assertEqual(self.selector.view().status, 'portfolio')

    def test_conclusive_loss_during_apply_retires_preference_even_if_scope_returns(self):
        view = self.choose_x()
        request = self.selector.select(view.selected.ref)
        self.assertFalse(self.selector.complete(request, self.snapshot(enrolled=(self.enrolled[1],))))
        self.assert_neutral()
        self.assertTrue(self.selector.complete(self.selector.refresh(), self.snapshot()))
        self.assertEqual(self.selector.view().status, 'portfolio')

    def test_evidence_expiring_during_resolution_cannot_commit_a_preference(self):
        # Trusted clock ticks between validation and commit.
        times = iter(())
        self.selector = self.api.Selector(lambda: next(times, self.now))
        ticket = self.selector.activate('profile-a')
        self.assertTrue(self.selector.complete(ticket, self.snapshot()))
        ref = self.selector.view().options[0].ref
        request = self.selector.select(ref)
        times = iter((100, 110))
        self.assertFalse(self.selector.complete(request, self.snapshot(expires_at=110)))
        self.now = 110
        self.assert_neutral()
        self.assertTrue(self.selector.complete(self.selector.refresh(), self.snapshot()))
        self.assertEqual(self.selector.view().status, 'portfolio')

    def test_only_fresh_complete_empty_evidence_emits_empty_state(self):
        self.choose_x()
        self.assertTrue(self.selector.complete(self.selector.refresh(), self.snapshot(enrolled=())))
        self.assert_neutral('empty')
        self.now += 10
        self.assert_neutral()

    def test_late_responses_cannot_publish_even_after_switch_away_and_back(self):
        view = self.choose_x()
        old_a = self.selector.select(view.options[1].ref)
        b = self.selector.activate('profile-b')
        self.assertFalse(self.selector.complete(old_a, self.snapshot()))
        self.assert_neutral('pending')
        new_a = self.selector.activate('profile-a')
        self.assertFalse(self.selector.complete(old_a, self.snapshot()))
        self.assertFalse(self.selector.complete(b, self.snapshot(profile='profile-b')))
        self.assert_neutral('pending')
        self.assertTrue(self.selector.complete(new_a, self.snapshot()))
        current = self.selector.view()
        self.assertEqual(current.selected.title, 'Private X')
        self.assertFalse(self.selector.complete(old_a, self.snapshot()))
        self.assertFalse(self.selector.complete(new_a, self.snapshot()))  # Consumed ticket.
        self.assertEqual(self.selector.view(), current)
        self.assertIsNone(self.selector.select(view.selected.ref))  # Old ref is retired.
        self.assert_neutral()

    def test_invalidation_and_overlapping_refreshes_retire_outstanding_work(self):
        self.choose_x()
        old = self.selector.refresh()
        self.selector.invalidate()
        self.assert_neutral()
        self.assertFalse(self.selector.complete(old, self.snapshot()))
        old_refresh = self.selector.refresh()
        new_refresh = self.selector.refresh()
        self.assertFalse(self.selector.complete(old_refresh, self.snapshot()))
        self.assert_neutral('pending')
        self.assertTrue(self.selector.complete(new_refresh, self.snapshot()))
        self.assertEqual(self.selector.view().selected.title, 'Private X')
        self.selector.invalidate()
        self.assert_neutral()

    def test_unresolved_profile_has_no_choices_or_pending_authorization(self):
        self.choose_x()
        self.assertIsNone(self.selector.activate(None))
        self.assertIsNone(self.selector.refresh())
        self.assertFalse(self.selector.complete(None, self.snapshot()))
        self.assert_neutral()

import unittest

from ai_sandbox_factory.connectors.companion import repository_api as api


def grant(forge='github', mode='contribute', issues=False):
    return {'forge': forge, 'mode': mode, 'issues': issues}


class RepositoryOperations(unittest.TestCase):
    def test_read_only_allows_project_requests_and_ci_reads(self):
        for forge, paths in (
                ('github', ('', 'pulls?state=open', 'pulls/12', 'actions/runs?branch=ai-example',
                            'actions/runs/12/jobs', 'actions/jobs/13/logs', 'commits/abc123/status')),
                ('gitlab', ('', 'merge_requests?scope=all', 'merge_requests/12', 'pipelines?ref=ai-example',
                            'pipelines/12/jobs', 'jobs/13/trace', 'repository/commits/abc123/statuses'))):
            for path in paths:
                with self.subTest(forge=forge, path=path):
                    api.authorize(grant(forge, 'read'), 'GET', path)

    def test_read_only_rejects_request_and_issue_writes(self):
        for forge, method, path, body in (
                ('github', 'POST', 'pulls', {'title': 'Fix', 'head': 'ai-fix', 'base': 'main'}),
                ('github', 'POST', 'issues/12/comments', {'body': 'A note'}),
                ('gitlab', 'POST', 'merge_requests', {'title': 'Fix', 'source_branch': 'ai-fix', 'target_branch': 'main'}),
                ('gitlab', 'POST', 'issues/12/notes', {'body': 'A note'})):
            with self.subTest(path=path), self.assertRaisesRegex(api.Denied, 'Read only'):
                api.authorize(grant(forge, 'read'), method, path, body)

    def test_contribution_source_prefix_is_guidance_not_api_authorization(self):
        for forge, path, body in (
                ('github', 'pulls', {'title': 'Fix', 'head': 'existing-topic', 'base': 'main'}),
                ('gitlab', 'merge_requests', {'title': 'Fix', 'source_branch': 'existing/topic', 'target_branch': 'main'})):
            with self.subTest(forge=forge):
                api.authorize(grant(forge), 'POST', path, body)

    def test_github_comment_route_requires_pr_check_when_issues_are_off(self):
        route, _ = api.authorize(grant(), 'POST', 'issues/12/comments', {'body': 'A note'})
        self.assertTrue(route.pr_comment)

    def test_optional_issue_changes_require_the_explicit_grant(self):
        for forge, method, path, body in (
                ('github', 'POST', 'issues', {'title': 'Bug'}),
                ('github', 'PATCH', 'issues/12', {'state': 'closed'}),
                ('gitlab', 'POST', 'issues', {'title': 'Bug'}),
                ('gitlab', 'PUT', 'issues/12', {'state_event': 'close'}),
                ('gitlab', 'POST', 'issues/12/notes', {'body': 'A note'})):
            with self.subTest(forge=forge, path=path):
                with self.assertRaisesRegex(api.Denied, 'Create and update issues is off'):
                    api.authorize(grant(forge), method, path, body)
                api.authorize(grant(forge, issues=True), method, path, body)

    def test_merge_approval_credentials_settings_and_graphql_are_not_routes(self):
        for forge, method, path in (
                ('github', 'PUT', 'pulls/12/merge'), ('github', 'POST', 'pulls/12/reviews'),
                ('github', 'POST', 'keys'), ('github', 'PATCH', ''), ('github', 'POST', 'graphql'),
                ('github', 'PUT', 'contents/README.md'), ('github', 'POST', 'git/refs'),
                ('gitlab', 'PUT', 'merge_requests/12/merge'), ('gitlab', 'POST', 'merge_requests/12/approve'),
                ('gitlab', 'POST', 'access_tokens'), ('gitlab', 'PUT', ''),
                ('gitlab', 'POST', 'repository/commits'), ('gitlab', 'POST', 'graphql')):
            with self.subTest(forge=forge, path=path), self.assertRaisesRegex(api.Denied, 'does not provide'):
                api.authorize(grant(forge, issues=True), method, path, {})

    def test_issue_deletion_is_not_a_supported_mutation(self):
        for forge in ('github', 'gitlab'):
            with self.subTest(forge=forge), self.assertRaises(api.Denied):
                api.authorize(grant(forge, issues=True), 'DELETE', 'issues/12')

    def test_paths_cannot_escape_the_selected_repository(self):
        for path in ('../pulls', 'pulls/12/../../keys', 'pulls/%31%32', 'pulls/12%2fmerge',
                     'https://other.example.com/pulls', '//other.example.com/pulls', 'pulls#ignored'):
            with self.subTest(path=path), self.assertRaises(api.Denied):
                api.authorize(grant(), 'GET', path)

    def test_cross_project_creation_fields_are_denied(self):
        for forge, path, body in (
                ('github', 'pulls', {'title': 'Fix', 'head': 'another:ai-fix', 'base': 'main'}),
                ('github', 'pulls', {'title': 'Fix', 'head': 'ai-fix', 'base': 'main', 'head_repo': 'another/project'}),
                ('gitlab', 'merge_requests', {'title': 'Fix', 'source_branch': 'ai-fix', 'target_branch': 'main',
                                             'target_project_id': 123})):
            with self.subTest(forge=forge), self.assertRaises(api.Denied):
                api.authorize(grant(forge), 'POST', path, body)

    def test_unknown_queries_and_automatic_merge_fields_are_denied(self):
        with self.assertRaisesRegex(api.Denied, 'Unsupported query fields'):
            api.authorize(grant(), 'GET', 'pulls?destination=https://other.example.com')
        with self.assertRaisesRegex(api.Denied, 'Unsupported JSON fields'):
            api.authorize(grant('gitlab'), 'PUT', 'merge_requests/12', {'merge_when_pipeline_succeeds': True})

    def test_duplicate_queries_do_not_have_ambiguous_interpretations(self):
        with self.assertRaisesRegex(api.Denied, 'one value'):
            api.authorize(grant(), 'GET', 'pulls?state=open&state=closed')

    def test_query_values_remain_data_and_round_trip_through_encoding(self):
        route, target = api.authorize(grant(), 'GET', 'actions/runs?branch=ai-fix%26status%3Dsuccess')
        self.assertEqual(target, 'actions/runs?branch=ai-fix%26status%3Dsuccess')
        self.assertEqual(route.path, 'actions/runs')

    def test_update_only_supports_opening_and_closing_not_merging(self):
        for forge, method, path, body in (
                ('github', 'PATCH', 'pulls/12', {'state': 'merged'}),
                ('gitlab', 'PUT', 'merge_requests/12', {'state_event': 'merge'})):
            with self.subTest(forge=forge), self.assertRaisesRegex(api.Denied, 'merging is not an API operation'):
                api.authorize(grant(forge), method, path, body)

    def test_slash_prefixed_gitlab_prose_is_preserved(self):
        body = {'body': '/usr/bin is the installation directory.\n\n/merge'}
        api.authorize(grant('gitlab'), 'POST', 'merge_requests/12/notes', body)
        self.assertEqual(body['body'], '/usr/bin is the installation directory.\n\n/merge')

    def test_only_log_routes_allow_the_log_download_redirect_handling(self):
        for forge, path in (('github', 'actions/jobs/12/logs'), ('gitlab', 'jobs/12/trace')):
            self.assertTrue(api.authorize(grant(forge), 'GET', path)[0].log)
        self.assertFalse(api.authorize(grant(), 'GET', 'pulls/12')[0].log)

    def test_help_uses_the_same_read_only_and_optional_issue_choices(self):
        read = api.help_routes(grant(mode='read'))
        self.assertTrue(all(row.startswith('GET ') for row in read))
        self.assertNotIn('POST /issues', api.help_routes(grant()))
        self.assertIn('POST /issues', api.help_routes(grant(issues=True)))

    def test_body_shape_and_field_errors_are_actionable(self):
        for body, reason in (([], 'JSON object'), ({}, 'Missing JSON fields'),
                             ({'title': 123, 'head': 'ai-fix', 'base': 'main'}, 'must be text'),
                             ({'title': 'Fix', 'head': 'ai-fix', 'base': 'main', 'draft': 'yes'}, 'draft')):
            with self.subTest(body=body), self.assertRaisesRegex(api.Denied, reason):
                api.authorize(grant(), 'POST', 'pulls', body)


if __name__ == '__main__':
    unittest.main()

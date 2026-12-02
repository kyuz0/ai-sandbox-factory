import unittest

from ai_sandbox_factory import repositories


class RepositoryChoices(unittest.TestCase):
    def test_github_case_changes_keep_the_host_and_companion_token_binding(self):
        from ai_sandbox_factory.connectors.companion.repository_store import identity
        first, = repositories.settings([{'url':'https://github.com/Owner/Project'}])
        second, = repositories.settings([{'url':'https://github.com/owner/project'}])
        self.assertEqual(repositories.identifier(first), repositories.identifier(second))
        self.assertEqual(identity(first), identity(second))
        self.assertEqual(identity(first), repositories.identifier(first))
        self.assertNotEqual(identity({**first,'forge':'gitlab'}), identity({**second,'forge':'gitlab'}))

    def test_trailing_dns_dot_uses_the_public_service_and_api(self):
        url, forge = repositories.project_url('https://github.com./owner/project')
        self.assertEqual((url,forge), ('https://github.com/owner/project','github'))
        self.assertEqual(repositories.api_base({'url':url,'forge':forge}), 'https://api.github.com')
        with self.assertRaisesRegex(ValueError, 'uses GitHub'):
            repositories.project_url('https://github.com./owner/project', 'gitlab')
        for url in ('https://./owner/project','https://github.com../owner/project'):
            with self.subTest(url=url), self.assertRaisesRegex(ValueError,'valid DNS hostname'):
                repositories.project_url(url,'github')

    def test_browser_help_keeps_the_full_setup_reference(self):
        self.assertIn('https://github.com/kyuz0/ai-sandbox-factory/blob/main/docs/repository-access.md',
                      str(repositories.help_blocks()))

    def test_github_project_and_clone_urls_match(self):
        expected = ('https://github.com/example/project', 'github')
        for value in ('https://github.com/example/project', 'https://GITHUB.com:443/example/project.git/',
                      ' https://github.com/example/project/ '):
            with self.subTest(value=value):
                self.assertEqual(repositories.project_url(value), expected)

    def test_gitlab_nested_project_and_custom_port(self):
        value = 'https://gitlab.example.com:8443/team/subgroup/project.git'
        url, forge = repositories.project_url(value, 'gitlab')
        self.assertEqual((url, forge), ('https://gitlab.example.com:8443/team/subgroup/project', 'gitlab'))
        self.assertEqual(repositories.api_base({'url': url, 'forge': forge}), 'https://gitlab.example.com:8443/api/v4')

    def test_url_identity_is_not_a_sibling_prefix(self):
        first, sibling = repositories.settings([{'url': 'https://github.com/example/project'},
                                                {'url': 'https://github.com/example/project-other'}])
        self.assertNotEqual(repositories.identifier(first), repositories.identifier(sibling))

    def test_parent_paths_and_encoded_separators_are_rejected(self):
        for path in ('team/../project', 'team/%2e%2e/project', 'team//project', 'team/project%2fother',
                     'team/project%5cother', 'team/project%252fother', 'team/project%00'):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, 'project path'):
                repositories.project_url('https://gitlab.example.com/' + path, 'gitlab')

    def test_no_authentication_material_in_url_diagnostic(self):
        secret = 'synthetic-url-secret'
        with self.assertRaises(ValueError) as caught:
            repositories.project_url('https://user:' + secret + '@github.com/example/project')
        self.assertNotIn(secret, str(caught.exception))
        self.assertIn('set up the token separately', str(caught.exception))

    def test_repository_urls_cannot_change_request_kind(self):
        for value in ('http://github.com/example/project', 'git@github.com:example/project.git',
                      'https://github.com/example/project?api=true', 'https://github.com/example/project#main',
                      'https://github.com/example/project name'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                repositories.project_url(value)

    def test_hosting_service_is_an_explicit_choice_for_custom_hosts(self):
        self.assertEqual(repositories.project_url('https://code.example.com/example/project', 'github')[1], 'github')
        for forge in ('other', '', False):
            with self.subTest(forge=forge), self.assertRaisesRegex(ValueError, 'Choose GitHub or GitLab'):
                repositories.project_url('https://code.example.com/example/project', forge)

    def test_github_requires_owner_and_repository(self):
        with self.assertRaisesRegex(ValueError, 'exactly an owner and repository'):
            repositories.project_url('https://github.com/owner/group/project')

    def test_read_only_does_not_enable_issue_mutations(self):
        with self.assertRaisesRegex(ValueError, 'Creating and updating issues changes the repository'):
            repositories.settings([{'url': 'https://github.com/example/project', 'mode': 'read', 'issues': True}])

    def test_modes_and_issue_switch_do_not_coerce_values(self):
        for choice in ({'mode': 'admin'}, {'issues': 'false'}):
            with self.subTest(choice=choice), self.assertRaises(ValueError):
                repositories.settings([{'url': 'https://github.com/example/project', **choice}])

    def test_default_naming_guidance_and_empty_prefix(self):
        first, second = repositories.settings([{'url': 'https://github.com/example/first'},
                                               {'url': 'https://github.com/example/second', 'branch_prefix': ''}])
        self.assertEqual(first['branch_prefix'], 'ai-')
        self.assertEqual(second['branch_prefix'], '')
        self.assertEqual(first['mode'], 'contribute')

    def test_prefix_uses_git_branch_format_without_a_length_cap(self):
        for prefix in ('agent/', 'team-' + 'x' * 200):
            with self.subTest(prefix=prefix):
                self.assertEqual(repositories.settings([{'url': 'https://github.com/example/project',
                                                         'branch_prefix': prefix}])[0]['branch_prefix'], prefix)
        for prefix in ('invalid..', 'bad branch ', '-leading-', 'name.lock/'):
            with self.subTest(prefix=prefix), self.assertRaisesRegex(ValueError, 'valid Git branch name'):
                repositories.settings([{'url': 'https://github.com/example/project', 'branch_prefix': prefix}])

    def test_tokens_must_be_supplied_separately(self):
        with self.assertRaisesRegex(ValueError, 'repository-login') as caught:
            repositories.settings([{'url': 'https://github.com/example/project', 'token': 'synthetic-token'}])
        self.assertNotIn('synthetic-token', str(caught.exception))

    def test_duplicate_canonical_connections_have_one_access_choice(self):
        with self.assertRaisesRegex(ValueError, 'listed more than once'):
            repositories.settings([{'url': 'https://github.com/example/project'},
                                   {'url': 'https://github.com/example/project.git', 'mode': 'read'}])

    def test_access_changes_reuse_the_exact_repository_credential_scope(self):
        row = {'url': 'https://gitlab.example.com/team/project', 'forge': 'gitlab'}
        first = repositories.settings([row])[0]
        second = repositories.settings([{**row, 'mode': 'read'}])[0]
        self.assertEqual(repositories.identifier(first), repositories.identifier(second))
        self.assertNotEqual(repositories.identifier(first), repositories.identifier({**first, 'forge': 'github'}))

    def test_public_configuration_contains_choices_only(self):
        config = {'repositories': [{'url': 'https://github.com/example/project', 'issues': True}],
                  'unrelated_private_value': 'synthetic-private'}
        public = repositories.public_connections(config)
        self.assertEqual(len(public), 1)
        self.assertEqual(set(next(iter(public.values()))), repositories.FIELDS)
        self.assertNotIn('synthetic-private', str(public))

    def test_token_setup_command_names_the_sandbox_and_project(self):
        import shlex
        row = repositories.settings([{'url': 'https://gitlab.example.com/team/project', 'forge': 'gitlab'}])[0]
        self.assertEqual(shlex.split(repositories.login_command(row, 'example')),
                         ['ai-sandbox-factory', 'repository-login', 'example', row['url']])


if __name__ == '__main__':
    unittest.main()

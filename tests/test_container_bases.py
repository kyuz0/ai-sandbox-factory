"""Keep Factory-owned container stages on the supported Debian baseline."""
from pathlib import Path
import re
import unittest


ROOT = Path(__file__).resolve().parents[1] / 'ai_sandbox_factory'


class ContainerBaseTests(unittest.TestCase):
    def test_owned_bases_explicitly_select_debian_13(self):
        count = 0
        for dockerfile in ROOT.rglob('Dockerfile*'):
            relative = dockerfile.relative_to(ROOT)
            # Profile authors choose their own Linux images. The bundled profiles
            # and editable authoring example are not Factory-managed runtimes.
            if relative.parts[0] == 'profiles' or relative.is_relative_to(
                    Path('containers/dev/profile-authoring/example')):
                continue
            if relative == Path('containers/scratch/Dockerfile'):
                # This archive is loaded as the guest filesystem. Factory runs
                # no container from it. Check the entire vendor recipe here.
                self.assertRegex(dockerfile.read_text(),
                                 r'\AFROM docker\.io/library/docker:29\.\d+\.\d+-dind@sha256:[0-9a-f]{64}\n'
                                 r'RUN apk add --no-cache socat curl\n?\Z')
                continue
            stages = set()
            for line in dockerfile.read_text().splitlines():
                match = re.match(r'FROM\s+(\S+)', line, re.I)
                if not match:
                    continue
                image = match[1]
                previous_stage = image in stages
                alias = re.search(r'\sAS\s+(\S+)', line, re.I)
                if alias:
                    stages.add(alias[1])
                if image == '${BASE_IMAGE}' or previous_stage:
                    continue
                if image == '${CODEX_IMAGE}':
                    # Only the pinned native binary is copied from Factory's Codex image.
                    self.assertEqual(dockerfile.relative_to(ROOT), Path('containers/session-transfer/Dockerfile'))
                    self.assertEqual(line, 'FROM ${CODEX_IMAGE} AS native-codex')
                    self.assertIn('COPY --from=native-codex /usr/local/bin/factory-agent /usr/local/bin/factory-codex',
                                  dockerfile.read_text())
                    continue
                if image.startswith('docker.io/nousresearch/hermes-agent@'):
                    # Only the vendor application is copied into the Factory workspace.
                    self.assertEqual(relative, Path('containers/hermes/Dockerfile'))
                    self.assertRegex(line, r'^FROM docker\.io/nousresearch/hermes-agent@sha256:[0-9a-f]{64} AS upstream$')
                    source = dockerfile.read_text().splitlines()
                    self.assertEqual([s for s in source if s.upper().startswith('FROM ')],
                                     [line, 'FROM ${BASE_IMAGE}'])
                    self.assertEqual([s for s in source if '--from=upstream' in s],
                                     ['COPY --from=upstream /opt/hermes /opt/hermes'])
                    continue
                if image.startswith('docker.io/amazon/aws-cli:'):
                    # Vendor tooling is copied into our own Debian runtime.
                    self.assertIn(' AS awscli', line)
                    continue
                self.assertRegex(image, r'^docker\.io/library/(?:node|python|debian):')
                self.assertIn('trixie', image, str(dockerfile.relative_to(ROOT)))
                count += 1
        self.assertGreaterEqual(count, 9)

    def test_credential_companions_keep_immutable_base_digests(self):
        for name in ('containers/inference/Dockerfile', 'connectors/companion/Dockerfile'):
            first = (ROOT / name).read_text().splitlines()[0]
            self.assertRegex(first, r'trixie[^@\s]*@sha256:[0-9a-f]{64}$', name)

    def test_aws_cli_uses_only_the_official_pinned_dockerhub_image(self):
        dockerfile = ROOT / 'containers/aws-access/client/Dockerfile'
        source = dockerfile.read_text()
        self.assertRegex(source, r'(?m)^FROM docker\.io/amazon/aws-cli:2\.\d+\.\d+@sha256:[0-9a-f]{64} AS awscli$')
        self.assertIn('COPY --from=awscli /usr/local/aws-cli /usr/local/aws-cli', source)
        # An ECR fallback would put fresh builds back on the quota that caused
        # the failures even while published Factory images stayed on Docker Hub.
        sources = [*ROOT.rglob('Dockerfile*'), *ROOT.rglob('*.py'),
                   *(ROOT.parent / 'scripts').rglob('*.py')]
        for path in sources:
            self.assertNotIn('public.ecr.aws/aws-cli/aws-cli', path.read_text(), str(path.relative_to(ROOT.parent)))


if __name__ == '__main__':
    unittest.main()

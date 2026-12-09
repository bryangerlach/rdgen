import base64
import json
import os
import tempfile
from unittest import mock

import pyzipper
from django.conf import settings
from django.core.cache import cache
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings

from .api_views import validate_generate_params
from .advanced_keys import ADVANCED_KEYS
from .forms import GenerateForm
from .views import get_full_url, _norm_hex_color
from .versions import (
    _fetch_versions,
    get_release_versions,
    is_supported_version,
    latest_release_version,
    version_choices,
)


# Stand-in for the GitHub releases lookup in tests that only care about the
# resulting choices.  Already filtered and sorted like _fetch_versions().
TEST_RELEASES = [
    ('1.5.5', True),
    ('1.5.4', False),
    ('1.5.3', False),
    ('1.5.1', False),
    ('1.5.0', False),
]


def patch_releases():
    return mock.patch(
        'rdgenerator.versions._fetch_versions',
        return_value=list(TEST_RELEASES),
    )


class ThemeColorValidationTests(SimpleTestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        patcher = patch_releases()
        patcher.start()
        self.addCleanup(patcher.stop)

    base = {
        'platform': 'windows',
        'version': '1.5.3',
        'exename': 'client',
        'direction': 'both',
        'installation': 'installationY',
        'settings': 'settingsY',
        'theme': 'system',
        'themeDorO': 'default',
        'passApproveMode': 'password-click',
        'permissionsType': 'custom',
    }

    def _form(self, **overrides):
        data = dict(self.base)
        data.update(overrides)
        return GenerateForm(data)

    def test_theme_colors_accept_hash_or_bare_hex(self):
        form = self._form(themeColor='ff8800', themeSurfaceLight='#FFF6E9')
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data['themeColor'], '#FF8800')
        self.assertEqual(form.cleaned_data['themeSurfaceLight'], '#FFF6E9')

    def test_blank_theme_color_means_stock(self):
        form = self._form(themeColor='', themeSurfaceDark='   ')
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data['themeColor'], '')
        self.assertEqual(form.cleaned_data['themeSurfaceDark'], '')

    def test_bad_theme_color_is_rejected(self):
        for value in ('red', '#ff880', '#gg8800', '#ff8800ff'):
            with self.subTest(value=value):
                form = self._form(themeColor=value)
                self.assertFalse(form.is_valid())
                self.assertIn('themeColor', form.errors)

    def test_api_normalizes_theme_colors(self):
        data = dict(self.base)
        data.update({
            'themeColor': 'ff8800',
            'themeSurfaceLight': '#FFF6E9',
            'themeSurfaceDark': '',
            'themeMeColor': '#00AA66',
        })
        cleaned, errors = validate_generate_params(data)
        self.assertEqual(errors, {})
        self.assertEqual(cleaned['themeColor'], '#FF8800')
        self.assertEqual(cleaned['themeSurfaceLight'], '#FFF6E9')
        self.assertEqual(cleaned['themeSurfaceDark'], '')
        self.assertEqual(cleaned['themeMeColor'], '#00AA66')

    def test_api_rejects_bad_theme_color(self):
        data = dict(self.base)
        data['themeMeColor'] = 'green'
        _, errors = validate_generate_params(data)
        self.assertIn('themeMeColor', errors)

    def test_norm_hex_color(self):
        self.assertEqual(_norm_hex_color('ff8800'), '#FF8800')
        self.assertEqual(_norm_hex_color('#ff8800'), '#FF8800')
        self.assertEqual(_norm_hex_color(''), '')
        self.assertEqual(_norm_hex_color('nope'), '')

    def test_verification_method_defaults_to_both(self):
        form = self._form()
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data['verificationMethod'], 'use-both-passwords')

    def test_verification_method_accepts_one_time(self):
        form = self._form(verificationMethod='use-temporary-password')
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(
            form.cleaned_data['verificationMethod'], 'use-temporary-password')

    def test_api_verification_method_defaults_to_both(self):
        cleaned, errors = validate_generate_params(dict(self.base))
        self.assertEqual(errors, {})
        self.assertEqual(cleaned['verificationMethod'], 'use-both-passwords')

    def test_api_accepts_allow_drm_capture(self):
        cleaned, errors = validate_generate_params(
            dict(self.base, allowDrmCapture=True))
        self.assertEqual(errors, {})
        self.assertTrue(cleaned['allowDrmCapture'])

        cleaned, errors = validate_generate_params(dict(self.base))
        self.assertEqual(errors, {})
        self.assertFalse(cleaned['allowDrmCapture'])


class VersionSourceTests(SimpleTestCase):
    """The version list is built from the official RustDesk releases."""

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def test_fetch_filters_drafts_old_and_non_version_tags(self):
        api_releases = [
            {'tag_name': 'nightly', 'prerelease': True, 'draft': False},
            {'tag_name': 'fdroid-version', 'prerelease': True, 'draft': False},
            {'tag_name': '1.6.0', 'prerelease': True, 'draft': False},
            {'tag_name': '1.5.9', 'prerelease': False, 'draft': False},
            {'tag_name': '1.5.1', 'prerelease': False, 'draft': True},
            {'tag_name': '1.4.9', 'prerelease': False, 'draft': False},
            {'tag_name': '1.5.0', 'prerelease': False, 'draft': False},
        ]
        response = mock.Mock()
        response.json.return_value = api_releases
        with mock.patch(
            'rdgenerator.versions.requests.get', return_value=response
        ) as get:
            versions = _fetch_versions()

        get.assert_called_once()
        self.assertEqual(
            [tag for tag, _ in versions], ['1.6.0', '1.5.9', '1.5.0'])
        self.assertTrue(dict(versions)['1.6.0'])
        self.assertFalse(dict(versions)['1.5.9'])

    def test_failed_fetch_falls_back_to_known_versions(self):
        with mock.patch('rdgenerator.versions._last_good', None), mock.patch(
            'rdgenerator.versions.requests.get', side_effect=OSError('offline')
        ):
            versions = get_release_versions()
        self.assertIn('1.5.4', dict(versions))
        self.assertTrue(is_supported_version(latest_release_version()))

    def test_choices_are_dynamic_and_mark_prereleases(self):
        with patch_releases():
            choices = version_choices()
            self.assertEqual(
                [value for value, _ in choices],
                ['master', '1.5.5', '1.5.4', '1.5.3', '1.5.1', '1.5.0'],
            )
            labels = dict(choices)
            self.assertIn('pre-release', labels['1.5.5'])
            self.assertNotIn('pre-release', labels['1.5.4'])
            self.assertIn('master', labels)
            self.assertEqual(latest_release_version(), '1.5.4')

    def test_supported_version_shape(self):
        self.assertTrue(is_supported_version('master'))
        self.assertTrue(is_supported_version('1.5.0'))
        self.assertTrue(is_supported_version('1.5.0-beta.1'))
        self.assertTrue(is_supported_version('2.0.0'))
        self.assertFalse(is_supported_version('1.4.9'))
        self.assertFalse(is_supported_version('nightly'))
        self.assertFalse(is_supported_version(''))
        self.assertFalse(is_supported_version(None))

    def test_form_defaults_to_latest_stable_release(self):
        with patch_releases():
            form = GenerateForm()
        self.assertEqual(form.fields['version'].initial, '1.5.4')
        self.assertEqual(
            list(form.fields['version'].choices)[0][0], 'master')

    def test_form_accepts_prerelease_and_rejects_old_versions(self):
        with patch_releases():
            base = {
                'platform': 'windows',
                'exename': 'client',
                'direction': 'both',
                'installation': 'installationY',
                'settings': 'settingsY',
                'theme': 'system',
                'themeDorO': 'default',
                'passApproveMode': 'password-click',
                'permissionsType': 'custom',
            }
            form = GenerateForm(dict(base, version='1.5.5'))
            self.assertTrue(form.is_valid(), form.errors)
            self.assertEqual(form.cleaned_data['version'], '1.5.5')

            form = GenerateForm(dict(base, version='1.4.9'))
            self.assertFalse(form.is_valid())
            self.assertIn('version', form.errors)

    def test_api_defaults_to_latest_stable_release(self):
        with patch_releases():
            data = {
                'platform': 'windows',
                'exename': 'client',
                'direction': 'both',
                'installation': 'installationY',
                'settings': 'settingsY',
                'theme': 'system',
                'themeDorO': 'default',
                'passApproveMode': 'password-click',
                'permissionsType': 'custom',
            }
            cleaned, errors = validate_generate_params(data)
            self.assertEqual(errors, {})
            self.assertEqual(cleaned['version'], '1.5.4')

            cleaned, errors = validate_generate_params(
                dict(data, version='1.5.5'))
            self.assertEqual(errors, {})
            self.assertEqual(cleaned['version'], '1.5.5')

            cleaned, errors = validate_generate_params(
                dict(data, version='master'))
            self.assertEqual(errors, {})
            self.assertEqual(cleaned['version'], 'master')

            _, errors = validate_generate_params(
                dict(data, version='1.4.9'))
            self.assertIn('version', errors)


class GetFullUrlTests(SimpleTestCase):
    def setUp(self):
        self.request = RequestFactory().get('/', HTTP_HOST='127.0.0.1:8000')

    @override_settings(GENURL='', PROTOCOL='https')
    def test_uses_request_host_without_genurl(self):
        self.assertEqual(get_full_url(self.request), 'https://127.0.0.1:8000')

    @override_settings(GENURL='https://rdgen.example.com:4433/', PROTOCOL='https')
    def test_uses_genurl(self):
        self.assertEqual(get_full_url(self.request), 'https://rdgen.example.com:4433')

    @override_settings(GENURL='rdgen.example.com:8000', PROTOCOL='http')
    def test_adds_protocol_to_genurl_without_one(self):
        self.assertEqual(get_full_url(self.request), 'http://rdgen.example.com:8000')


@override_settings(GENURL='https://rdgen.example.com', PROTOCOL='https')
class GeneratorViewTests(TestCase):
    def setUp(self):
        cwd = os.getcwd()
        tmp = tempfile.TemporaryDirectory()
        os.chdir(tmp.name)
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.chdir, cwd)
        cache.clear()
        self.addCleanup(cache.clear)
        patcher = patch_releases()
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_workflow_downloads_zip_from_genurl(self):
        github = mock.Mock(status_code=200)
        github.json.return_value = {'workflow_run_id': 1, 'html_url': ''}
        with mock.patch('rdgenerator.views.requests.post', return_value=github) as post:
            self.client.post('/generator', {
                'platform': 'windows',
                'version': '1.5.3',
                'exename': 'client',
                'direction': 'both',
                'installation': 'installationY',
                'settings': 'settingsY',
                'theme': 'system',
                'themeDorO': 'default',
                'passApproveMode': 'password-click',
                'permissionsType': 'custom',
                'allowDrmCapture': 'on',
            }, HTTP_HOST='127.0.0.1')

        post.assert_called_once()
        zip_url = json.loads(post.call_args.kwargs['json']['inputs']['zip_url'])
        self.assertEqual(zip_url['url'], 'https://rdgen.example.com')

        # The generated custom_.txt must hide RustDesk's "Powered by" link
        # through the built-in option, not by rewriting the translation.
        zip_path = os.path.join('temp_zips', zip_url['file'])
        with pyzipper.AESZipFile(zip_path) as zf:
            zf.setpassword(settings.ZIP_PASSWORD.encode())
            secrets = json.loads(zf.read('secrets.json'))
        custom = json.loads(base64.b64decode(secrets['custom']))
        self.assertEqual(custom['override-settings']['hide-powered-by-me'], 'Y')
        self.assertEqual(custom['override-settings']['allow-drm-capture'], 'Y')
        self.assertEqual(
            custom['default-settings']['verification-method'],
            'use-both-passwords')


class AdvancedKeysCatalogTests(SimpleTestCase):
    def test_catalog_entries_are_complete_and_unique(self):
        keys = [item['key'] for item in ADVANCED_KEYS]
        self.assertEqual(len(keys), len(set(keys)), 'duplicate advanced settings key')
        for item in ADVANCED_KEYS:
            for field in ('group', 'key', 'values', 'default', 'sample', 'hint'):
                self.assertIn(field, item, f'{item.get("key", "?")} is missing {field}')
            self.assertNotIn('=', item['key'], 'key must be a bare option name')

    def test_owned_sections_match_the_form(self):
        sections = {'General', 'Security', 'Permissions', 'Visual', 'Other'}
        for item in ADVANCED_KEYS:
            if item.get('owned'):
                self.assertIn(item['owned'], sections, item['key'])

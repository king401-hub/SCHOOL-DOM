from django.test import TestCase
from rest_framework.test import APIClient

from users.authentication import SESSION_TIMED_OUT


class SessionTimedOutMessageTests(TestCase):
    def _assert_friendly(self, response):
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()['detail'], SESSION_TIMED_OUT)
        self.assertEqual(response.json()['code'], 'token_not_valid')

    def test_bad_access_token(self):
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION='Bearer not-a-token')
        self._assert_friendly(client.get('/api/facegate/fleet/devices/'))

    def test_bad_refresh_token(self):
        self._assert_friendly(APIClient().post('/api/token/refresh/', {'refresh': 'nope'}, format='json'))

    def test_web_refresh_endpoint(self):
        response = APIClient().post('/api/auth/refresh/', {'refresh': 'nope'}, format='json')
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()['message'], SESSION_TIMED_OUT)

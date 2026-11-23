import os
import re

from locust import HttpUser, between, task


class StudentJourney(HttpUser):
    wait_time = between(1, 3)

    def on_start(self):
        username = os.environ.get('LOADTEST_STUDENT_USERNAME', '')
        password = os.environ.get('LOADTEST_STUDENT_PASSWORD', '')
        if not username or not password:
            self.environment.runner.quit()
            return

        login_page = self.client.get('/login/', name='GET /login/')
        csrf_token = login_page.cookies.get('csrftoken')
        if not csrf_token:
            match = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', login_page.text)
            csrf_token = match.group(1) if match else ''
        if not csrf_token:
            login_page.failure('Could not obtain a CSRF token from the sign-in page.')
            self.stop(force=True)
            return

        response = self.client.post(
            '/login/',
            data={'username': username, 'password': password, 'role': 'student'},
            headers={'X-CSRFToken': csrf_token},
            name='POST /login/',
        )
        if response.status_code not in {200, 302, 303} or 'Log in' in response.text:
            response.failure('Student sign-in failed; verify load-test account configuration.')
            self.stop(force=True)

    @task(7)
    def dashboard(self):
        self.client.get('/dashboard/', name='GET /dashboard/')

    @task(2)
    def notifications(self):
        self.client.get('/notifications/', name='GET /notifications/')

    @task(1)
    def own_student_detail(self):
        path = os.environ.get('LOADTEST_STUDENT_PATH', '')
        if path.startswith('/student/'):
            self.client.get(path, name='GET /student/{id}/')

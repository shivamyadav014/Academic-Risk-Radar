import os

from celery import Celery

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'academic_risk_radar.settings')

app = Celery('academic_risk_radar')
app.config_from_object('django.conf:settings', namespace='CELERY')
app.autodiscover_tasks()

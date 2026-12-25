# visionmon_app/routing.py
from django.urls import re_path
from . import consumers

websocket_urlpatterns = [
    re_path(r"ws/monitor-alerts/$", consumers.MonitorAlertConsumer.as_asgi()),
    re_path(r'ws/llm_output/$', consumers.LLMOutputConsumer.as_asgi()),
]
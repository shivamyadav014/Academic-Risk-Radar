from django.urls import path

from . import views

app_name = 'chatbot'

urlpatterns = [
    path('conversations/', views.conversations, name='conversations'),
    path('conversations/<uuid:conversation_id>/', views.conversation_detail, name='conversation_detail'),
    path(
        'conversations/<uuid:conversation_id>/messages/',
        views.send_message,
        name='send_message',
    ),
]

# unblocked/urls.py
#
# This file defines the URL patterns for our 'unblocked' app.

from django.urls import path
from . import views

urlpatterns = [
    path('', views.index, name='index'),
]

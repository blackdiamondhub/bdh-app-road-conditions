"""Placeholder views; the guest UI and settings land in later commits."""
from django.http import HttpResponse


def index(request):
    return HttpResponse("Road Conditions")


def settings_page(request):
    return HttpResponse("Road Conditions settings")
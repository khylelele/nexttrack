"""System checks: report invalid recommender settings at startup (runserver, check, test)."""
from django.core.checks import Error, register

from .strategies import weight_errors


@register()
def check_scoring_weights(app_configs=None, **kwargs):
    return [Error(msg, hint='Set it to a number >= 0, e.g. 1.0.', id='recommender.E001')
            for msg in weight_errors()]

"""System checks: report invalid recommender settings at startup (runserver, check, test)."""
from django.conf import settings
from django.core.checks import Error, register

from .strategies import STRATEGY_NAMES, strategy_error, weight_errors


@register()
def check_scoring_weights(app_configs=None, **kwargs):
    return [Error(msg, hint='Set it to a number >= 0, e.g. 1.0.', id='recommender.E001')
            for msg in weight_errors()]


@register()
def check_strategy_name(app_configs=None, **kwargs):
    msg = strategy_error(settings.NEXTTRACK_STRATEGY)
    if not msg:
        return []
    return [Error(f'NEXTTRACK_STRATEGY: {msg}',
                  hint=f'Set NEXTTRACK_STRATEGY to one of: {", ".join(STRATEGY_NAMES)}.',
                  id='recommender.E002')]

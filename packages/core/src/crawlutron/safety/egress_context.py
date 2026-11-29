"""The app's egress vocabulary, injected once into the reusable URL library."""

from __future__ import annotations

from crawlutron.config.env import EnvDecisionMemo
from safe_url import EgressContext, configure_egress_context

APP_PRIVATE_HOSTS = ("localhost", "host.docker.internal")


def _new_private_target_decision() -> EnvDecisionMemo:
    return EnvDecisionMemo(
        "CRAWLUTRON_ALLOW_PRIVATE_TARGETS",
        default=False,
        logger_name=__name__,
        warning="SSRF private-target guard DISABLED: %s",
    )


APP_PRIVATE_TARGET_ENV = _new_private_target_decision().env_name


def configure_app() -> None:
    """Install the service's private host and env decision at the library boundary."""
    decision = _new_private_target_decision()
    configure_egress_context(
        EgressContext(
            private_hosts=APP_PRIVATE_HOSTS,
            private_target_env=APP_PRIVATE_TARGET_ENV,
            private_target_decision=decision.decide,
        )
    )

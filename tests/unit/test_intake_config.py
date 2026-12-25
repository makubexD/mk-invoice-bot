"""Unit tests for the config-derived intake settings (D165, D171)."""

from pathlib import Path
from typing import Literal

import pytest

from invoicebot.config.loader import load_config
from invoicebot.config.models import Config, MailerSink
from invoicebot.pipeline.intake_config import field_ask_setup, intake_settings, review_flow_ids

EXAMPLE = Path(__file__).resolve().parents[2] / "config" / "example.yaml"


def test_intake_settings_carry_the_reprocess_interval() -> None:
    """D171: the /reprocesar interval reaches the command context's roles from the config."""
    cfg = load_config(EXAMPLE)

    settings = intake_settings(cfg)

    assert settings.roles.reprocess_min_interval_s == cfg.limits.reprocess_min_interval_s == 600


@pytest.mark.parametrize("github_enabled", [True, False])
def test_intake_settings_carry_the_ops_repo_only_with_github_on(github_enabled: bool) -> None:
    """R-5.11, D255: the veto's roles name the ops repo of the learned links, None when GitHub is off."""
    cfg = load_config(EXAMPLE)
    github = cfg.gaps.github.model_copy(update={"enabled": github_enabled})
    cfg = cfg.model_copy(update={"gaps": cfg.gaps.model_copy(update={"github": github})})

    roles = intake_settings(cfg).roles

    assert roles.mirror_repo == (cfg.gaps.github.repo if github_enabled else None)
    assert cfg.gaps.github.repo


def test_review_flow_ids_name_the_flows_whose_mailer_waits_for_review() -> None:
    """D194, D203: a flow is a review flow only when its mailer is ``send: review`` or ``if_doubtful``."""
    cfg = load_config(EXAMPLE)
    mailer_flows = {
        name for name, flow in cfg.flows.items() if any(isinstance(sink, MailerSink) for sink in flow.sinks)
    }

    def with_send(send: Literal["review", "auto", "if_doubtful"]) -> Config:
        flows = {
            name: flow.model_copy(
                update={
                    "sinks": [
                        sink.model_copy(update={"send": send}) if isinstance(sink, MailerSink) else sink
                        for sink in flow.sinks
                    ]
                }
            )
            for name, flow in cfg.flows.items()
        }
        return cfg.model_copy(update={"flows": flows})

    assert mailer_flows
    assert review_flow_ids(with_send("review")) == mailer_flows
    assert review_flow_ids(with_send("if_doubtful")) == mailer_flows
    assert review_flow_ids(with_send("auto")) == frozenset()


def test_own_rucs_by_profile_follow_the_rules_of_each_profiles_flows() -> None:
    """BR-E09, D220: a profile is offered the own RUCs its flows route, not every own RUC."""
    cfg = load_config(EXAMPLE)

    own = field_ask_setup(cfg).own_rucs_by_profile

    assert own["yo"] == frozenset({cfg.owner.ruc, cfg.work.ruc})
    assert own["asistente"] == frozenset({cfg.owner.ruc})


def test_own_rucs_by_profile_leave_out_a_flow_routed_by_dni() -> None:
    """BR-E09, D220: a profile whose only flow routes by the DNI is offered no own RUC."""
    cfg = load_config(EXAMPLE)
    profiles = {
        **cfg.profiles,
        "asistente": cfg.profiles["asistente"].model_copy(update={"flows": ["personal_dni"]}),
    }

    own = field_ask_setup(cfg.model_copy(update={"profiles": profiles})).own_rucs_by_profile

    assert own["asistente"] == frozenset()

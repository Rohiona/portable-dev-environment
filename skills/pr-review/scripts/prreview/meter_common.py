"""Shared validation for provider counters. Never include record contents in errors."""

from datetime import datetime, timedelta, timezone
import re

from .core import require

METADATA_ERROR = "実行環境の記録を確認してください。"
VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+(?:[-+][A-Za-z0-9]+(?:[.-][A-Za-z0-9]+)*){0,2}")
MODEL = re.compile(r"(?:claude-|gpt-|o(?=[0-9]))[a-z0-9]+(?:[.-][a-z0-9]+)*")
EFFORTS = {"minimal", "none", "low", "medium", "high", "xhigh", "max", "ultra", "adaptive"}


class Environment:
    """Compare configured identity against models in actual response/usage events."""

    def __init__(self):
        self.versions = set()
        self.efforts = set()
        self.requested = set()
        self.families = set()
        self.actual = set()

    def configure(self, *, version=None, effort=None, model=None):
        if version is not None:
            require(isinstance(version, str) and len(version) <= 64 and VERSION.fullmatch(version),
                    METADATA_ERROR)
            self.versions.add(version)
        if effort is not None:
            require(isinstance(effort, str) and effort in EFFORTS, METADATA_ERROR)
            self.efforts.add(effort)
        self.observe(model, requested=True)

    def observe(self, model, *, requested=False):
        if model is None or model == "<synthetic>":
            return
        require(isinstance(model, str) and len(model) <= 96
                and re.fullmatch(r"[a-zA-Z0-9]+(?:[.-][a-zA-Z0-9]+)*", model), METADATA_ERROR)
        # Selection aliases and unrecognized account labels are never saved as model IDs.
        if requested and model in ("sonnet", "opus", "haiku", "fable"):
            self.families.add(model)
        if MODEL.fullmatch(model) and any(c.isdigit() for c in model):
            (self.requested if requested else self.actual).add(model)

    def report(self, thinking):
        models = sorted(self.actual)
        model = models[0] if len(models) == 1 else None
        if len(models) > 1 or len(self.versions) > 1 or len(self.efforts) > 1:
            status = "mixed"
        elif not model:
            status = "unknown"
        elif ((self.requested and self.requested != self.actual)
              or not self.families.issubset(model.split("-"))):
            status = "mismatch"
        else:
            status = "ok"
        return dict(model=model, models=models, model_status=status, thinking_tokens=thinking,
                    cli_version=next(iter(self.versions)) if len(self.versions) == 1 else None,
                    effort=next(iter(self.efforts)) if len(self.efforts) == 1 else None)


def count(n):
    require(type(n) is int and 0 <= n <= 10**16, "使用量の数値が不正です。")
    return n


def timestamp(s):
    if not isinstance(s, str):
        return None
    try:
        dt = datetime.fromisoformat(s[:-1] + "+00:00" if s.endswith("Z") else s)
        if dt.utcoffset() is not None:
            return (dt - datetime(1970, 1, 1, tzinfo=timezone.utc)) // timedelta(milliseconds=1)
    except (ValueError, OverflowError):
        pass
    return None

.PHONY: eval eval-replay ci-regression secret-scan

EVAL_OUTPUT ?= $(CURDIR)/evals/results/local/evaluation.json
EVAL_REFERENCE ?= $(CURDIR)/evals/results/reference.json
EVAL_REPLAY_OUTPUT ?= $(CURDIR)/evals/results/local/replay.json
CI_BASELINE ?= $(CURDIR)/evals/quick-baseline.json
DOCKER ?= docker
GITLEAKS_IMAGE := ghcr.io/gitleaks/gitleaks@sha256:e1b35e12a8c6fa8901f060459cfb6b2fc4c484d3afbe3b029733a3bbfab07055

eval:
	cd backend && uv run --locked python -m breakwater.evaluate --output "$(EVAL_OUTPUT)" $(if $(filter 1,$(EVAL_LIVE_MODELS)),--live-models)

eval-replay:
	cd backend && uv run --locked python -m breakwater.evaluate --output "$(EVAL_REPLAY_OUTPUT)" --replay-reference "$(EVAL_REFERENCE)"

ci-regression:
	cd backend && uv run --locked python -m breakwater.regression_gate --baseline "$(CI_BASELINE)"

secret-scan:
	$(DOCKER) run --rm -v "$(CURDIR):/repo:ro" \
		-e GIT_CONFIG_COUNT=1 -e GIT_CONFIG_KEY_0=safe.directory -e GIT_CONFIG_VALUE_0=/repo \
		$(GITLEAKS_IMAGE) git --redact --no-banner --log-opts=--all /repo

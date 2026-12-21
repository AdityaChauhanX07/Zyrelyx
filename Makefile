.PHONY: eval eval-replay

EVAL_OUTPUT ?= $(CURDIR)/evals/results/local/evaluation.json
EVAL_REFERENCE ?= $(CURDIR)/evals/results/reference.json
EVAL_REPLAY_OUTPUT ?= $(CURDIR)/evals/results/local/replay.json

eval:
	cd backend && uv run --locked python -m breakwater.evaluate --output "$(EVAL_OUTPUT)" $(if $(filter 1,$(EVAL_LIVE_MODELS)),--live-models)

eval-replay:
	cd backend && uv run --locked python -m breakwater.evaluate --output "$(EVAL_REPLAY_OUTPUT)" --replay-reference "$(EVAL_REFERENCE)"

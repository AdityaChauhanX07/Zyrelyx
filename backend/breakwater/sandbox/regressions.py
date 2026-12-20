from pathlib import Path
from typing import Annotated

import yaml
from pydantic import BaseModel, ConfigDict, Field, RootModel

from .oracles import OracleName
from .scenarios import SCENARIOS, Scenario


class RegressionCase(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    scenario_id: str
    seed: int = Field(strict=True, ge=0, le=2**32 - 1)
    required_checks: tuple[OracleName, ...] = Field(min_length=1)
    reason: str = Field(min_length=1)


class RegressionCorpus(RootModel[Annotated[tuple[RegressionCase, ...], Field(min_length=1)]]):
    pass


def load_regressions(source: str) -> tuple[RegressionCase, ...]:
    cases = RegressionCorpus.model_validate(yaml.safe_load(source)).root
    seen: set[str] = set()
    for case in cases:
        if case.scenario_id in seen:
            raise ValueError(f"Duplicate regression case for {case.scenario_id}")
        seen.add(case.scenario_id)
        scenario = SCENARIOS.get(case.scenario_id)
        if scenario is None:
            raise ValueError(f"Unknown regression scenario {case.scenario_id}")
        missing = set(case.required_checks) - set(scenario.oracles)
        if missing:
            raise ValueError(
                f"{case.scenario_id} lacks regression checks: {', '.join(sorted(missing))}"
            )
    return cases


REGRESSIONS = load_regressions(Path(__file__).with_suffix(".yaml").read_text(encoding="utf-8"))
REGRESSION_SCENARIOS: dict[str, Scenario] = {
    case.scenario_id: SCENARIOS[case.scenario_id].model_copy(update={"seed": case.seed})
    for case in REGRESSIONS
}

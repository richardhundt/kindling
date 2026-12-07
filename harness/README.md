# Kindling Harness Surface (Ring 1 + Ring 2)

This directory is the scoped, git-tracked mutable surface for harness evolution:

- `skills/<name>/SKILL.md` — **Ring 2 procedural memory** loaded on demand by `kindling.skills:SkillsPlugin`.
- `capabilities.py` — **Ring 1 deterministic turn & tool middleware** (Pydantic AI `AbstractCapability` subclasses wired via `AgentConfig.capabilities`).
- `prompts/<role>/*.jinja` — **Ring 2 role prompt overrides** (optional; overrides `prompts/`).
- `patch.yml` — **Firebox overlay** wiring evolved Ring 1/Ring 2 artifacts into a deployment without modifying Kindling's kernel, host, Gate, or Docker isolation (Ring 0).

`iter-000` starts empty here so baseline benchmarks measure the unmodified stock harness first.

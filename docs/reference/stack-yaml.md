# Referencia de `.agentic/stack.yaml`

Generada por `scripts/docs/generate.py` desde `KEY_REFERENCE` en `agentic/core/knowledge/domain/stack.py`. Lista cada clave que el sistema lee, con el tipo con que la lee la función lectora y qué significa que falte. No se edita a mano.

## `product`

- **Presencia**: obligatoria
- **Se lee como**: `str`
- **Si falta**: no tiene valor por defecto: falta la clave y el stack no carga
- **Qué es**: string, a slug: the name the product goes by, the label of every span and metric
- **Lector**: `agentic.core.knowledge.domain.stack.product`

## `setup`

- **Presencia**: opcional
- **Se lee como**: `dict[str, str]`
- **Si falta**: mapa vacío (`{}`)
- **Qué es**: mapping of step name to one-line command, run once when a checkout is born
- **Lector**: `agentic.core.knowledge.domain.stack.setup`

## `checks`

- **Presencia**: obligatoria
- **Se lee como**: `dict[str, str]`
- **Si falta**: no tiene valor por defecto: falta la clave y el stack no carga
- **Qué es**: mapping of check name to one-line command: how the product says its code is sound
- **Lector**: `agentic.core.knowledge.domain.stack.checks`

## `witness`

- **Presencia**: opcional
- **Se lee como**: `str | None`
- **Si falta**: ausente = desactivado (el lector devuelve `None`)
- **Qué es**: string, one command whose last printed line is the path of the code the checks measured
- **Lector**: `agentic.core.knowledge.domain.stack.witness`

## `parallel_checks`

- **Presencia**: opcional
- **Se lee como**: `bool`
- **Si falta**: `false`
- **Qué es**: boolean: true lets the delivery gate run the declared checks concurrently
- **Lector**: `agentic.core.knowledge.domain.stack.parallel_checks`

## `affected_checks`

- **Presencia**: opcional
- **Se lee como**: `dict[str, str]`
- **Si falta**: mapa vacío (`{}`)
- **Qué es**: mapping of check name to its affected-only command, which carries the token `{base}`
- **Lector**: `agentic.core.knowledge.domain.stack.affected_checks`

## `affected_fallback`

- **Presencia**: opcional
- **Se lee como**: `tuple[str, ...]`
- **Si falta**: lista vacía (`()`)
- **Qué es**: list of globs whose change forces the full form of every check: the inputs with no reliable mapping to the tests they can break
- **Lector**: `agentic.core.knowledge.domain.stack.affected_fallback`

## `delivery_checks`

- **Presencia**: opcional
- **Se lee como**: `tuple[str, ...]`
- **Si falta**: lista vacía (`()`)
- **Qué es**: list of check names the delivery gate runs at every subtask delivery; absent means no tiers: every delivery runs all of `checks`
- **Lector**: `agentic.core.knowledge.domain.stack.delivery_checks`

## `forbidden`

- **Presencia**: opcional
- **Se lee como**: `tuple[Forbidden, ...]`
- **Si falta**: lista vacía (`()`)
- **Qué es**: list of mappings of `pattern`, `extensions` and `reason`: suppressions a Developer may not add
- **Lector**: `agentic.core.knowledge.domain.stack.forbidden`

## `design`

- **Presencia**: opcional
- **Se lee como**: `Design | None`
- **Si falta**: ausente = desactivado (el lector devuelve `None`)
- **Subclaves**: `prototype`, `entry`, `sample_app`, `compare`, `captures`, `visual`
- **Qué es**: mapping of `prototype`, `entry`, `sample_app`, `compare`, `captures` and `visual`: the static prototype, its approved captures and how its screens are looked at. The globs of `visual` match segment by segment (`*` does not cross `/`), unlike `captures[].paths`; a bare directory matches only that exact path, so use `<dir>/**`
- **Lector**: `agentic.core.knowledge.domain.stack.design`

## `ci`

- **Presencia**: opcional
- **Se lee como**: `tuple[str, ...]`
- **Si falta**: lista vacía (`()`)
- **Qué es**: list of GitHub check-run names that gate a merge when the product trusts its CI
- **Lector**: `agentic.core.knowledge.domain.stack.ci`

## `performance`

- **Presencia**: opcional
- **Se lee como**: `dict[str, perf.Scenario]`
- **Si falta**: mapa vacío (`{}`)
- **Subclaves**: `seed`, `measure`, `volume`, `volume_unit`, `limits`
- **Qué es**: mapping of scenario name to a mapping of `seed`, `measure`, `volume`, `volume_unit` and `limits`, read only by `agentic perf`
- **Lector**: `agentic.core.knowledge.domain.stack.performance`

## `rerun_checks`

- **Presencia**: opcional
- **Se lee como**: `dict[str, RerunForm]`
- **Si falta**: mapa vacío (`{}`)
- **Subclaves**: `command`, `test_id`
- **Qué es**: mapping of check name to a mapping of `command` and `test_id`: the failed-tests-only form of the check. `command` may carry `{failed_ids}` once, as a bare word: the system fills it with the ids `test_id` found in the red run, shell-quoted, space-joined, in order, at most 50, no regex escaping; an id it cannot insert safely, or over 32768 bytes of ids, reruns the whole command. E.g. for Playwright's list reporter, which prints `file:line:col` on a `›` line, a `test_id` of `(?m)^(?:  ✘ +\d+ | +\d+\) | +)\[[^\]]+\] › (\S+?:\d+):\d+ ›` (`file:line` without the `:col`) and the command `npx playwright test {failed_ids}`
- **Lector**: `agentic.core.knowledge.domain.stack.rerun_checks`

## `ci_covers`

- **Presencia**: opcional
- **Se lee como**: `Mapping[str, CiCover]`
- **Si falta**: el valor que calcula el lector
- **Subclaves**: `job`, `failed`
- **Qué es**: mapping of check name to a mapping of `job` and `failed`: the CI job that runs the same suite and the pattern of a failed line, so a full check that times out is deferred to it
- **Lector**: `agentic.core.knowledge.domain.stack.ci_covers`

## `ci_dispatch`

- **Presencia**: opcional
- **Se lee como**: `CiDispatch | None`
- **Si falta**: ausente = desactivado (el lector devuelve `None`)
- **Subclaves**: `workflow`, `sha_input`
- **Qué es**: mapping of `workflow` (a bare file name under .github/workflows/) and `sha_input`; requires `ci`. A head that touches .github/ is judged by a workflow_dispatch run of the base branch's workflow at that sha, and without the key it runs the local suite ([ADR-0080](../adr/0080-un-producto-con-ci-corre-su-nivel-completo-solo-en-github.md))
- **Lector**: `agentic.core.knowledge.domain.stack.ci_dispatch`

## `full_on_ci`

- **Presencia**: opcional
- **Se lee como**: `tuple[str, ...]`
- **Si falta**: lista vacía (`()`)
- **Qué es**: list of check names: the checks whose full form CI runs, on the integrated head. Each is declared under `checks` and `affected_checks`; requires `ci`
- **Lector**: `agentic.core.knowledge.domain.stack.full_on_ci`

## `api_break_line`

- **Presencia**: opcional
- **Se lee como**: `ApiBreakLine | None`
- **Si falta**: ausente = desactivado (el lector devuelve `None`)
- **Subclaves**: `prefix`, `check`, `step`
- **Qué es**: mapping of `prefix` (ends in `:`), `check` and `step`: the line a pull request body carries for an approved API break, the CI check that fails without it and the name of its step; the system writes the line and puts it back instead of restarting the task
- **Lector**: `agentic.core.knowledge.domain.stack.api_break_line`

## `check_budgets`

- **Presencia**: opcional
- **Se lee como**: `dict[str, float]`
- **Si falta**: mapa vacío (`{}`)
- **Qué es**: mapping of check name to a positive number of seconds, compared on the full run
- **Lector**: `agentic.core.knowledge.domain.stack.check_budgets`

## `merge_inert`

- **Presencia**: opcional
- **Se lee como**: `tuple[str, ...]`
- **Si falta**: lista vacía (`()`)
- **Qué es**: list of path globs none of the checks reads, so master's gain there keeps a check pass
- **Lector**: `agentic.core.knowledge.domain.stack.merge_inert`

## `risk_areas`

- **Presencia**: opcional
- **Se lee como**: `tuple[DeclaredRiskArea, ...]`
- **Si falta**: lista vacía (`()`)
- **Qué es**: list of mappings of `id` (a kebab-case slug, never a built-in risk id), `description` (one line) and optionally `paths` (fnmatch globs): the areas of risk the PjM classifies against besides the built-in ones
- **Lector**: `agentic.core.knowledge.domain.stack.risk_areas`

## `internal_paths`

- **Presencia**: opcional
- **Se lee como**: `InternalDeclaration`
- **Si falta**: las dos listas vacías
- **Subclaves**: `tests`, `other`
- **Qué es**: mapping of `tests` and/or `other` to lists of globs the internal task path may touch
- **Lector**: `agentic.core.knowledge.domain.internal_declaration.internal_paths`

## `security_paths`

- **Presencia**: opcional
- **Se lee como**: `dict[SecurityArea, tuple[str, ...]]`
- **Si falta**: mapa vacío (`{}`)
- **Qué es**: mapping of security area (`sign-in`, `permissions`, `tenant-data`, `route-or-input`, `external-content`, `secrets`, `dependencies`, `ci-permissions`) to a non-empty list of fnmatch globs (case-sensitive, `*` crosses `/`, so `*/x` misses an `x` at the root) that only add to the built-in patterns of the area; read at the task's base, so an edit governs from the next task
- **Lector**: `agentic.core.knowledge.domain.stack.security_paths`

## `docs`

- **Presencia**: opcional
- **Se lee como**: `Docs | None`
- **Si falta**: ausente = desactivado (el lector devuelve `None`)
- **Subclaves**: `generate`, `paths`, `mode`
- **Qué es**: mapping of `generate` and `paths` and optionally `mode` (`commit` or `validate`): the command that rewrites generated docs, the globs it owns and whether a branch commits the output
- **Lector**: `agentic.core.knowledge.domain.stack.docs`

## `generated`

- **Presencia**: opcional
- **Se lee como**: `tuple[str, ...]`
- **Si falta**: lista vacía (`()`)
- **Qué es**: list of path globs the product generates, besides `docs.paths` and the lockfiles: they never count against a task's size budget
- **Lector**: `agentic.core.knowledge.domain.stack.generated`

## `verifications`

- **Presencia**: opcional
- **Se lee como**: `dict[str, Verification]`
- **Si falta**: mapa vacío (`{}`)
- **Subclaves**: `command`, `wall_s`
- **Qué es**: mapping of verification name to a mapping of `command` and `wall_s`: a long run the Developer's `run_check` takes to completion
- **Lector**: `agentic.core.knowledge.domain.stack.verifications`

## `check_timeouts`

- **Presencia**: opcional
- **Se lee como**: `dict[str, float]`
- **Si falta**: mapa vacío (`{}`)
- **Qué es**: mapping of check name to a positive number of seconds: the wall of that check
- **Lector**: `agentic.core.knowledge.domain.stack.check_timeouts`

## `not_ready_exit`

- **Presencia**: opcional
- **Se lee como**: `dict[str, int]`
- **Si falta**: mapa vacío (`{}`)
- **Qué es**: mapping of check or verification name to the exit code (1 to 255) that says the environment was not ready
- **Lector**: `agentic.core.knowledge.domain.stack.not_ready_exit`

## `adr_naming`

- **Presencia**: opcional
- **Se lee como**: `Literal['numbered', 'dated']`
- **Si falta**: el valor que calcula el lector
- **Qué es**: `numbered` or `dated`: how the product names its ADRs (`NNNN-slug.md` or `yyyymmdd-slug.md`); on `dated`, landing renames a branch's numbered ADR to the dated form instead of renumbering it
- **Lector**: `agentic.core.knowledge.domain.stack.adr_naming`

## `stacking`

- **Presencia**: opcional
- **Se lee como**: `bool`
- **Si falta**: `false`
- **Qué es**: boolean: true lets a part start on its Ready same-split parent's branch, once the launch judgement reads it; absent means false, the launch of today
- **Lector**: `agentic.core.knowledge.domain.stack.stacking`

## `hotspots`

- **Presencia**: opcional
- **Se lee como**: `tuple[str, ...]`
- **Si falta**: lista vacía (`()`)
- **Qué es**: list of path globs that group paths: two task footprints overlap when each has a path matching the same glob; nothing reads it yet
- **Lector**: `agentic.core.knowledge.domain.stack.hotspots`

## `footprint_ignore`

- **Presencia**: opcional
- **Se lee como**: `tuple[str, ...]`
- **Si falta**: lista vacía (`()`)
- **Qué es**: list of path globs whose paths never enter a task footprint, such as append-only glossaries and ADRs; nothing reads it yet
- **Lector**: `agentic.core.knowledge.domain.stack.footprint_ignore`

## `footprint_admission`

- **Presencia**: opcional
- **Se lee como**: `bool`
- **Si falta**: `true`
- **Qué es**: boolean: false is the switch that turns footprint-aware admission off; absent means true; nothing reads it yet
- **Lector**: `agentic.core.knowledge.domain.stack.footprint_admission`

## `merge_disjoint`

- **Presencia**: opcional
- **Se lee como**: `bool`
- **Si falta**: `false`
- **Qué es**: boolean: true lets a merge rely on the pull request's green checks when master's delta since that pass is disjoint, once a consumer reads it; absent means false, the merge of today
- **Lector**: `agentic.core.knowledge.domain.stack.merge_disjoint`

## `merge_batch`

- **Presencia**: opcional
- **Se lee como**: `bool`
- **Si falta**: `false`
- **Qué es**: boolean: true lets several approved pull requests land on one shared CI run; absent means false; the merge verb lets a member of a green batch merge with no fresh CI run, and the poller composes the batch from approved pull requests
- **Lector**: `agentic.core.knowledge.domain.stack.merge_batch`

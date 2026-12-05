# Planner

The local backend: the workspace store, the HTTP routes the browser calls, the bounded product agent and the workers behind them.

## entrances
- http: a browser's requests reach the workspace and its routes
  handler: build_app in planner/server.py
  trust: browser
- tool batch: the tool calls a model returns are checked and run for one case
  handler: BoundedAgent in planner/agent.py
  trust: model

## invariants
- foreign origin refused: A request whose Origin header is outside the allowed set is answered 403 and reaches no route.
  over: the three origins nearest a configured one (another address, another port, another site), with the configured origin still served
  via: test_configured_tailnet_origin_can_use_workspace_without_allowing_other_origins
  because: the server listens on the tailnet, so any page open in the operator's browser could otherwise read and write the workspace
  crossing: browser -> workspace
  entrances: http
  refuted: turned off the origin check in the middleware -> test_configured_tailnet_origin_can_use_workspace_without_allowing_other_origins went red (2026-12-05)
  kinds: none
- tailnet grants are exact: A configured browser origin that is broad or malformed stops the server from starting.
  over: a wildcard, an unspecified address, a public address, userinfo, a path, port zero and an upper-case scheme
  via: test_tailnet_origin_configuration_rejects_broad_or_malformed_grants
  because: one loose entry in SELDINGER_BROWSER_ORIGINS would open the workspace to every origin it matches, with nothing on screen to show it
  refuted: dropped the range, userinfo, path, port and exact-scheme checks one at a time, then the refusal itself -> test_tailnet_origin_configuration_rejects_broad_or_malformed_grants went red each time (2026-12-05)
  kinds: none
- tool batch is all or nothing: A tool batch holding one call for an unknown tool, another case, another artifact version or an undeclared argument is rejected before any tool runs.
  over: six bad calls, each placed after a valid call in the same batch
  via: test_invalid_call_batch_is_rejected_before_any_tool_executes
  because: a call that slipped through would let the model read a case the operator did not open, and running the valid call beside it would leave the batch half done
  crossing: model -> workspace
  entrances: tool batch
  refuted: let an unknown tool through, then dropped the case, artifact version and schema checks one at a time -> test_invalid_call_batch_is_rejected_before_any_tool_executes went red each time (2026-12-05)
  kinds: none
- tool budget refuses the whole batch: A batch with more calls than the remaining tool budget runs no tool.
  over: two calls against a budget of one
  via: test_tool_budget_rejects_whole_batch
  because: a model that keeps asking for tools would otherwise run without bound on the operator's machine
  refuted: dropped the remaining-budget check -> test_tool_budget_rejects_whole_batch went red (2026-12-05)
  kinds: none
- stale revision refused: A write naming an artifact version other than the case's current one is refused and changes nothing.
  over: a measurement written against version 9 of a case at version 1
  via: test_measurement_stale_revision_409_no_write
  because: a write from an out-of-date screen would silently overwrite what another tab or worker saved after it
  refuted: dropped the version condition from the update -> test_measurement_stale_revision_409_no_write went red (2026-12-05)
  kinds: none
- one revision one winner: Two writes from the same revision never both land.
  over: a second connection that bumps the case between the first writer's read and its update
  via: test_revision_compare_and_swap_is_atomic_across_connections
  because: two accepted writes from revision 1 would leave revision 3 with one writer's work built on a state it never saw
  refuted: split the compare and swap into a read and an unconditional update -> test_revision_compare_and_swap_is_atomic_across_connections went red (2026-12-05)
  kinds: none

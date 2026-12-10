# Autonomous tasks

The `tasks` plugin manages Archie's durable autonomous tasks through the `tasks` namespace. It has no external credential and is enabled for every session because its operations are authorized by the orchestrator's session boundary.

Functions include `tasks.submit`, `tasks.list`, `tasks.get`, `tasks.write_plan`, `tasks.append_journal`, `tasks.append_review`, `tasks.block` and `tasks.finish`. Interactive sessions submit and inspect work; a task session can read tasks and write only its own task's artefacts and outcome.

The `/task` command is declared by this plugin. See [the plugin reference](../../docs/plugins.md) for the integration contract.

# Orca adapters

The Orca manifest and helper scripts for Orca hooks and automations.
They show one way to adapt the workflow to an orchestrator app. [`docs/hosts.md`](../../docs/hosts.md) describes the Orca route itself.

| Path | What it is |
|---|---|
| [`host.toml`](host.toml) | The command lines `pipeline.py` prints for Orca, and the install steps `npx ratified` prints. |
| [`due.py`](due.py) | Prechecks for the automations below. It exits 0 when there is work and 1 when there is none. |
| [`automations.py`](automations.py) | `npx ratified automations` runs it. It creates the automations below in Orca. |
| [`pr-review-tab.py`](pr-review-tab.py) | `UserPromptSubmit` hook that renames standalone PR review chats in Orca to `PR Review #<n>`. |
| [`worker-settings.py`](worker-settings.py) | Generates gitignored `bin/worker-settings.json` to keep unused skills off for worker launches. |

## Plugins

Three Orca plugins live in their own repo, [`ratified-orca-plugins`](https://github.com/moiz-imran/ratified-orca-plugins): Workflow Guard, Ticket Board and Diff Tour.
Its README has the install steps, the paths they assume and their environment variables.

They read files this repo writes, so a change to one of these formats needs a matching plugin change:

- Workflow Guard reads `bin/roles.toml`, `bin/roles.local.toml` and `bin/worker-settings.json`.
- Ticket Board reads the JSON from `pipeline.py status` and the files in `/tmp/<ticket>/`.
- Diff Tour reads and writes the `.difftour.json` file from `review-gate.py guide`.

## Automations

Each automation runs `due.py` as its precheck, so the agent starts only when there is work.
`due.py` keeps its last-run times in `~/.ratified/.state/`.
They are optional, and nothing creates them for you. Each run starts an agent and spends your subscription usage.
Run this from an Orca workspace, or add `--workspace <selector>`. The runs start in that workspace:

```sh
npx ratified automations                        # lists them, and which ones Orca has
npx ratified automations human-rows --dry-run    # prints the command and creates nothing
npx ratified automations digest human-rows       # creates these two
```

It uses the orchestrator's agent and model from `roles.toml`. It leaves an automation that Orca already has as it is.
If you change that model later, remove the automation in Orca and create it again.

`npx ratified doctor` fails when the last run of an enabled automation failed, or when its precheck timed out or crashed.
It checks only automations whose prompt or precheck names `.ratified` or `agent-workflow`.

| Automation | Schedule | Precheck | What the agent does |
|---|---|---|---|
| Workflow digest (`digest`) | Fridays at 18:00 | `python3 -I ~/.ratified/adapters/orca/due.py digest` | Runs `outcomes.py stats` and reads `gate-overrides.log`. Reports new findings patterns and gate overrides. Then runs `due.py digest --mark`. |
| PR bot comments (`pr-comments`) | weekdays, every hour from 10:00 to 18:00 | `python3 -I ~/.ratified/adapters/orca/due.py pr-comments` | Runs `due.py pr-comments --list`. Reads each new bot comment or review and says which ones need a change. Posts nothing. Then runs `due.py pr-comments --mark`. |
| Human review rows (`human-rows`) | weekdays at 19:00 | `python3 -I ~/.ratified/adapters/orca/due.py human-rows` | Runs `due.py human-rows --list`. Adds one `human` row per event with `outcomes.py add`, with one `--change` per requested change from the PR's review comments, as the playbook's human review step describes. |

The human-rows check needs no `--mark`. The rows it adds close it.
`due.py` maps short repo names to long ones through `REPO_ALIASES` or `[repo_aliases]` in `bin/gates.local.toml`. Both are empty by default. Add entries to `bin/gates.local.toml` when `outcomes.csv` and GitHub name a repo differently.

```sh
python3 -I due.py test            # self-checks
python3 -I automations.py test
```

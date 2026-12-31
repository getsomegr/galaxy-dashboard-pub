# Contributing to Galaxy Dashboard

Start with the [demo](README.md#quickstart). Open the dashboard, click the
black hole, then select PRISM and immich. Switch between the four
containers and check that the usage and logs follow your selection.

## What fits the first release

Users choose which machines Galaxy can access. Galaxy should discover
every running Docker container on those machines and group containers
by Compose project. Keep standalone containers visible too. A new
container should appear without anyone editing an app list.

See the [roadmap](ROADMAP.md) for planned work. If you have a feature in
mind, open a feature request and describe what you want to do on the board.

## Report a bug

Try the same steps in demo mode. Open a bug report with the steps, what
you expected and what happened. If the problem only affects configured
machines, say whether discovery runs locally or over SSH.

Use fictional machine names such as AURORA or PRISM. Share screenshots
from the demo only. Keep real logs, addresses, domains, usernames,
`config.json`, keys and tokens out of issues, commits and pull requests.

## Send a change

1. Create a branch from `main`. Keep the change focused on one problem.
2. Check the affected flow in the demo. For API or fixture changes, check
   the [demo contract](demo/README.md) and keep all sample data synthetic.
3. Open a pull request against `main`. Describe the change, link any
   related issue and list what you tested and what you could not check.

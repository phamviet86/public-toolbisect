# Contributing

Bug reports and pull requests are welcome.

- For a bug, include the command, the output, and a catalog that shows it. Remove private names first.
- Run `python3 -m unittest discover -s tests` before you open a pull request. Tests must run offline.
- Add a test with each fix. New reducer steps must make a schema smaller, or the reduction may never end.
- Keep the package free of dependencies.

`AGENTS.md` describes the layout.

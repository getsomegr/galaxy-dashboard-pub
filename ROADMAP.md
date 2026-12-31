# Roadmap to first release

- [x] Generic server: read machines from config.json, no hardcoded hosts,
      names, IPs, or SSH targets (the personal original has all three
      machines baked in; none of that ships here)
- [x] Docker discovery authoritative (MVP core): detect ALL running
      containers on each configured machine, grouped by Compose project.
      No manual app metadata required; optional overlay is post-MVP
- [x] Demo mode: fake machines/containers so anyone can preview the board
      with zero setup
- [x] Docker Compose packaging + first-run config check with plain errors
- [ ] Customization: machine count/names, colors, app icons/links
- [ ] Screenshots from demo mode (never from a real lab)
- [x] License (MIT) added; contributing notes before going public

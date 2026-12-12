# Changelog

All notable changes to this plugin are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and this project
adheres to [Semantic Versioning](https://semver.org).

## [0.6.0](https://github.com/pkloehn1/techdocs-authoring/compare/v0.5.1...v0.6.0) (2026-12-12)


### Features

* **commands:** add init, init-confirm and audit over a repository profile ([b06674e](https://github.com/pkloehn1/techdocs-authoring/commit/b06674ec9566927c6c73d10339de73ba84de4500)), closes [#29](https://github.com/pkloehn1/techdocs-authoring/issues/29)
* **hooks:** route document and comment writes, and answer document briefs ([799d666](https://github.com/pkloehn1/techdocs-authoring/commit/799d6665bee6d81e47fdaf4048d001429cbf5373)), closes [#28](https://github.com/pkloehn1/techdocs-authoring/issues/28) [#29](https://github.com/pkloehn1/techdocs-authoring/issues/29)
* route every document and comment write through the plugin, with a repository profile and audit ([e712065](https://github.com/pkloehn1/techdocs-authoring/commit/e7120658ad72d8fb6190156ce69d3d50eeeafa31))


### Bug Fixes

* **audit:** stop the suite audit when the profile's level is refused ([55c7b36](https://github.com/pkloehn1/techdocs-authoring/commit/55c7b3614e4b3d73c585877e5eca527878e9c586)), closes [#29](https://github.com/pkloehn1/techdocs-authoring/issues/29)
* **hooks:** hold only the repository's documents, and harden the profile ([b0eb186](https://github.com/pkloehn1/techdocs-authoring/commit/b0eb186df3b8462b371a1c759000480405eb30f5)), closes [#28](https://github.com/pkloehn1/techdocs-authoring/issues/28) [#29](https://github.com/pkloehn1/techdocs-authoring/issues/29)
* **hooks:** widen the brief match and keep a profile whose one field fails ([31e498c](https://github.com/pkloehn1/techdocs-authoring/commit/31e498cb1505f10d7fb2e35d1cdd50a8675a5b50)), closes [#28](https://github.com/pkloehn1/techdocs-authoring/issues/28) [#29](https://github.com/pkloehn1/techdocs-authoring/issues/29)


### Documentation

* **readme:** state what the brief match catches and what it misses ([7d882de](https://github.com/pkloehn1/techdocs-authoring/commit/7d882debe7d02a9314a30de1b4ed84ebafe682f7)), closes [#28](https://github.com/pkloehn1/techdocs-authoring/issues/28) [#29](https://github.com/pkloehn1/techdocs-authoring/issues/29)
* say what the routes, the profile and the audit do ([95e033c](https://github.com/pkloehn1/techdocs-authoring/commit/95e033cefcff64fecd424f9a271a26a470421f6a)), closes [#28](https://github.com/pkloehn1/techdocs-authoring/issues/28) [#29](https://github.com/pkloehn1/techdocs-authoring/issues/29)
* say which writes the routes hold and where init keeps its preview ([56f9e1e](https://github.com/pkloehn1/techdocs-authoring/commit/56f9e1e8c5eb1099618f92891850e5c3ff6e0461)), closes [#28](https://github.com/pkloehn1/techdocs-authoring/issues/28) [#29](https://github.com/pkloehn1/techdocs-authoring/issues/29)


### Build and CI

* **validate:** run the repository profile's self-test ([9077a33](https://github.com/pkloehn1/techdocs-authoring/commit/9077a33e871d28da6e7fa72b1b07aefe1dcb6f18)), closes [#29](https://github.com/pkloehn1/techdocs-authoring/issues/29)

## [0.5.1](https://github.com/pkloehn1/techdocs-authoring/compare/v0.5.0...v0.5.1) (2026-12-05)


### Bug Fixes

* **hooks:** check renamed-and-edited Markdown at commit ([74a3457](https://github.com/pkloehn1/techdocs-authoring/commit/74a3457d7a8f2ffdf742e323547d5c36cfc72033))
* **hooks:** check what a commit records from the work tree and -C ([c0e0878](https://github.com/pkloehn1/techdocs-authoring/commit/c0e08785f599c1ab747830e4c877a57ec1063eba))
* **hooks:** gate each subagent's first short-form write separately ([6a8c28d](https://github.com/pkloehn1/techdocs-authoring/commit/6a8c28da41ac9cfe82f4e6687b1c1918fa50e8e3))
* **hooks:** gate glab writes and only real git commit invocations ([bb1b06e](https://github.com/pkloehn1/techdocs-authoring/commit/bb1b06e2de096658e451b50308691b31e992c42e))
* **hooks:** hold staged and multi-edit Markdown to the MD013 limit ([1ecbe2d](https://github.com/pkloehn1/techdocs-authoring/commit/1ecbe2da2c68104c3899584c5fc81dc956080c1a))
* **hooks:** name the repository's issue and merge-request template sections ([e6530e2](https://github.com/pkloehn1/techdocs-authoring/commit/e6530e26cfb03bd3bd68576206187d89520846b1))
* **hooks:** recognise wrapped, keyword-led and quoted git commit forms ([10dc36e](https://github.com/pkloehn1/techdocs-authoring/commit/10dc36ed23502a8d3f994aa1f805cdcff681dc18))


### Documentation

* **authoring-reference:** add a status report skeleton and checklist ([0dcfea6](https://github.com/pkloehn1/techdocs-authoring/commit/0dcfea61f9a365dc6f7276b0304a15376eed4117))
* **authoring-reference:** default to one paragraph per line ([e4a232d](https://github.com/pkloehn1/techdocs-authoring/commit/e4a232d5c3af46dac09075a4d85062d96c4cea6b))
* **authoring-reference:** hold commit bodies to what was run or read ([39a9cbc](https://github.com/pkloehn1/techdocs-authoring/commit/39a9cbcea7f8e4ad5821874a4c01a7fb0ff1b18b))
* **authoring-reference:** put the destination's template ahead of the skeleton ([84d8689](https://github.com/pkloehn1/techdocs-authoring/commit/84d8689dba0d6c3872ec64de1c7e2a4188735ade))
* rejoin paragraphs broken mid-clause in the README and skill ([aa54a2f](https://github.com/pkloehn1/techdocs-authoring/commit/aa54a2f28e441b8bbcfc854f28e8b4341345324a))
* say what the gates now cover for subagents, glab and staged Markdown ([77fa28f](https://github.com/pkloehn1/techdocs-authoring/commit/77fa28f7ac5a52c28ce27b6a431e573705df12ca))

## [0.5.0](https://github.com/pkloehn1/techdocs-authoring/compare/v0.4.0...v0.5.0) (2026-10-22)


### Features

* **hooks:** hold Markdown edits to the repository's MD013 line length ([01289ae](https://github.com/pkloehn1/techdocs-authoring/commit/01289ae4eac4bcaba018a3b25a6a48dff106c0cc))
* **hooks:** hold Markdown edits to the repository's MD013 line length ([fa7cb7a](https://github.com/pkloehn1/techdocs-authoring/commit/fa7cb7a35a66d616880d2c457c4ab11fc6695cd5))


### Documentation

* **readme:** say what the line-length gate checks and how to turn it down ([2398eb6](https://github.com/pkloehn1/techdocs-authoring/commit/2398eb6694eec5b9331ab4b191d3324f0cd23cfc))
* **skill:** add the fix for an MD013 line-length finding ([50bf62d](https://github.com/pkloehn1/techdocs-authoring/commit/50bf62dcc5bdc0f7546cc8d40ba062b531d71702))
* **skill:** tell the model a line-length denial carries its fix ([3fa50ce](https://github.com/pkloehn1/techdocs-authoring/commit/3fa50cea8bbcd6adeb8949e2d4e8a95b896e1bc4))

## [0.4.0](https://github.com/pkloehn1/techdocs-authoring/compare/v0.3.1...v0.4.0) (2026-10-20)


### Features

* **hooks:** hold the first short-form write of a session against its checklist ([7a5d507](https://github.com/pkloehn1/techdocs-authoring/commit/7a5d50795614d8e881be81dd29b06840300f9d69))
* **hooks:** hold the first short-form write of a session against its checklist ([08de6b3](https://github.com/pkloehn1/techdocs-authoring/commit/08de6b36603a9c2290021ec8df5664319f8e01ae))


### Documentation

* **readme:** say what the short-form gate denies and how to turn it down ([77a91a9](https://github.com/pkloehn1/techdocs-authoring/commit/77a91a9a7b91ad94131b8c56e5fc85a1442727f4)), closes [#7](https://github.com/pkloehn1/techdocs-authoring/issues/7)
* **skill:** tell the model a gate denial is the checklist arriving ([00cb5ed](https://github.com/pkloehn1/techdocs-authoring/commit/00cb5ed511c0df3993f8b66c6a58d16ac1b1ccff))

## [0.3.1](https://github.com/pkloehn1/techdocs-authoring/compare/v0.3.0...v0.3.1) (2026-10-09)


### Build and CI

* **release:** put docs, tests and CI work in the changelog ([ac51fa4](https://github.com/pkloehn1/techdocs-authoring/commit/ac51fa4c6342e79e8e4b3642b9dc103c5eeabf4e))
* **release:** put docs, tests and CI work in the changelog ([bffba5d](https://github.com/pkloehn1/techdocs-authoring/commit/bffba5dd171716ca61b1db9758a9993514ec88ca))

## [0.3.0](https://github.com/pkloehn1/techdocs-authoring/compare/v0.2.0...v0.3.0) (2026-10-09)


### Features

* finish the short-form artifact set and enforce one artifact list ([932073e](https://github.com/pkloehn1/techdocs-authoring/commit/932073e67a2508fa84767efbd236dd0779e28976))
* **validate:** make the artifact list one source and enforce the rest agree ([8b80014](https://github.com/pkloehn1/techdocs-authoring/commit/8b80014463d3220c7669dbaac78769af11e46c14))

## [0.2.0](https://github.com/pkloehn1/techdocs-authoring/compare/v0.1.0...v0.2.0) (2026-06-03)


### Features

* initial techdocs-authoring plugin — technical-writer agent + authoring-reference skill ([ea69516](https://github.com/pkloehn1/techdocs-authoring/commit/ea695168e8060a1d9ef804a6dafa1f8290ebf85a))

## [0.1.0] - 2026-06-02

### Added
- `technical-writer` subagent: a documentation drafting/review persona with a
  scoped tool allow-list (`Read`, `Write`, `Edit`, `Grep`, `Glob`,
  `Bash(git:*)`, `WebFetch`, `WebSearch`), preloading the reference skill and
  working in its own context.
- `authoring-reference` skill (open Agent Skills format) with progressive
  disclosure:
  - `references/style-guide.md` — canonical style-guide selection, voice and
    mechanical conventions, screenshots/media, versioning and deprecation.
  - `references/doc-types-and-diataxis.md` — the Diataxis four-mode model and
    one-mode-per-page discipline.
  - `references/templates-and-checklists.md` — section skeletons + reviewer
    checklists for README, how-to, tutorial, reference, ADR, runbook, and
    release notes.
  - `references/single-sourcing-and-reuse.md` — conditional reuse, DITA tiers,
    and change-impact discipline.
  - `references/writing-process.md` — the Tongue and Quill writing process: a
    pre-publish self-check, the seven steps, leading with the bottom line, and a
    separate editing pass for clarity, conciseness, and correctness.
  - `references/docs-for-humans-and-agents.md` — dual-audience docs, the
    skill/tool/subagent/plugin separation, and agent-readable structure.
- CI: manifest-driven SemVer release via release-please, structural validation
  of the plugin/skill/agent frontmatter, and CodeQL scanning of GitHub Actions
  workflows.

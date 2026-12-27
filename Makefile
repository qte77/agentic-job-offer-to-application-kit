# Makefile — agentic-job-offer-to-application-kit
# `make help` lists every target; CONTRIBUTING.md §Commands is the prose reference.
#
# Recipes run under the default /bin/sh (POSIX — no `SHELL := bash`); `-e -u` keep
# the .ONESHELL recipes failing fast on the first error / unset variable.

.ONESHELL:
.SILENT:
.SHELLFLAGS := -eu -c
.DEFAULT_GOAL := help

# Results dir (PII, git-ignored): $AJOA_RESULTS_DIR, else its line in .env, else results/.
# One resolver for the shell side, the same order as AppSettings (scripts/results_dir.sh).
RESULTS := $(shell scripts/results_dir.sh)

.PHONY: \
	help \
	install_uv install install_docs_tools doctor \
	check lint format check_types check_complexity docs_lint \
	ingest chunk persist relevance_headless relevance_collect probe \
	preview trends_data ui_check ui_e2e ui_shots \
	changelog_new changelog_preview changelog_release

# MARK: Help

help: ## List available targets
	awk 'BEGIN { FS = ":.*##" } /^[a-zA-Z_-]+:.*##/ { printf "  %-19s %s\n", $$1, $$2 }' $(MAKEFILE_LIST)

# MARK: Setup

install_uv: ## Install the uv toolchain (prerequisite for `make install`)
	curl -LsSf https://astral.sh/uv/install.sh | sh

install: ## Sync the dev environment (uv) — needs uv (see `make install_uv`)
	uv sync

install_docs_tools: ## Install docs_lint tools — markdownlint-cli2 (npm) + lychee (cargo); needs npm + cargo
	npm install -g markdownlint-cli2
	cargo install lychee

doctor: ## Preflight: polyfetch checkout, Chromium on disk + launch, evidence library (FIX=1 installs Chromium — run unsandboxed)
	scripts/doctor.sh $(if $(FIX),--fix)

# MARK: Quality gates

check: ## Lint + types + complexity + format-check + offline tests + coverage (CI parity)
	uv run ruff check .
	uv run ruff format --check .
	uv run pyright src/ajoa_kit
	uv run complexipy src/ajoa_kit --max-complexity-allowed 10
	uv run pytest -m "not network" --cov=ajoa_kit --cov-report=term-missing

lint: ## Ruff lint
	uv run ruff check .

format: ## Ruff format (write)
	uv run ruff format .

check_types: ## Pyright type check
	uv run pyright src/ajoa_kit

check_complexity: ## Complexipy cognitive-complexity gate (max 10)
	uv run complexipy src/ajoa_kit --max-complexity-allowed 10

docs_lint: ## Markdown lint + link check (local)
	markdownlint-cli2 "*.md" "docs/**/*.md" "examples/**/*.md"
	lychee --config lychee.toml --no-progress *.md docs examples changelog.d

# MARK: Pipeline

ingest: ## Ingest JDs into <results dir>/jobs-raw.json (set POLYFETCH_DIR)
	scripts/ingest.sh

chunk: ## Batch the ingested corpus into <results dir>/batches/
	uv run ajoa-kit chunk

persist: ## Persist a relevance result: make persist FILE=<output.json>
	test -n "$(FILE)" || { echo "usage: make persist FILE=<workflow-output.json>"; exit 2; }
	uv run ajoa-kit persist "$(FILE)"

relevance_headless: ## Screen <results dir>/batches/ as detached `claude -p` slices (SLICES=4 or RANGES="s:n ..."); log in <results dir>/run/relevance/
	mkdir -p "$(RESULTS)/run/relevance"
	setsid nohup scripts/relevance_headless.sh >> "$(RESULTS)/run/relevance/run.log" 2>&1 < /dev/null &
	echo "started detached; follow $(RESULTS)/run/relevance/run.log, then run: make relevance_collect"

relevance_collect: ## Combine the slices from their workflow journals, then persist --merge (stops with a RANGES re-run line on gaps)
	uv run ajoa-kit collect-relevance "$(RESULTS)/run/relevance/sessions.txt" --out "$(RESULTS)/run/relevance/relevant.json"
	uv run ajoa-kit persist "$(RESULTS)/run/relevance/relevant.json" --merge

probe: ## Probe candidate slugs across ATS platforms (set POLYFETCH_DIR)
	uv run ajoa-kit probe

# MARK: Dashboard

preview: ## Serve the dashboard locally with real trends in a throwaway copy (ui/ stays data-free)
	# Mirror the gh-pages deploy: copy ui/ into a temp dir and inject the PII-free trends THERE, so
	# the source ui/ never holds data. Prefer local sources (public-data/trends.ndjson, then a data ref);
	# only fetch as a last resort. Non-fatal -> synthetic fallback when nothing is found.
	site="$$(mktemp -d)"
	cp -r ui/. "$$site/"
	dst="$$site/public/data/trends.ndjson"
	if [ -f public-data/trends.ndjson ]; then
		cp public-data/trends.ndjson "$$dst"
		echo "preview: using local public-data/trends.ndjson ($$(wc -l < "$$dst") records)"
	elif git show data:public-data/trends.ndjson > "$$dst" 2>/dev/null \
		|| git show origin/data:public-data/trends.ndjson > "$$dst" 2>/dev/null \
		|| { git fetch -q origin data 2>/dev/null && git show origin/data:public-data/trends.ndjson > "$$dst" 2>/dev/null; }; then
		echo "preview: bundled trends from the data branch ($$(wc -l < "$$dst") records)"
	else
		rm -f "$$dst"
		echo "preview: no real trends available -> synthetic fallback"
	fi
	# Also bundle daily + monthly so the granularity picker works locally (#187/#188) rather than
	# reverting to weekly: local public-data/ first, else the data branch; a missing series just
	# falls back to synthetic for that granularity.
	for f in trends-daily.ndjson trends-monthly.ndjson hiring-weekly.ndjson hiring-daily.ndjson hiring-monthly.ndjson; do
		d="$$site/public/data/$$f"
		if [ -f "public-data/$$f" ]; then
			cp "public-data/$$f" "$$d"
			echo "preview: local public-data/$$f ($$(wc -l < "$$d") records)"
		elif git show "data:public-data/$$f" > "$$d" 2>/dev/null || git show "origin/data:public-data/$$f" > "$$d" 2>/dev/null; then
			echo "preview: data-branch $$f ($$(wc -l < "$$d") records)"
		else
			rm -f "$$d"
		fi
	done
	# Real shortlist (PII) -> aggregate the per-lane results/<lane>/shortlist.json into the throwaway
	# copy ONLY; never written to source ui/, never bundled by gh-pages.yaml (published stays synthetic).
	uv run python scripts/build_ui_shortlist.py "$$site/public/data/shortlist.json"
	# Local-only company-hiring snapshot (#284): aggregate results/corpus.json into the throwaway copy
	# ONLY. Business data — never written to source ui/, never on the data branch (boundary guard);
	# gh-pages bundles none, so the dashboard's Companies tab stays hidden on the published site.
	uv run python scripts/build_ui_companies.py "$$site/public/data/companies.json"
	# Local per-company hiring detail (plan 006): copy the git-ignored results/ series into the
	# throwaway bundle ONLY (business data; gh-pages never bundles it, boundary guard forbids the branch).
	if [ -f "$(RESULTS)/hiring-companies.ndjson" ]; then
		cp "$(RESULTS)/hiring-companies.ndjson" "$$site/public/data/hiring-companies.ndjson"
		echo "preview: bundled local per-company hiring ($$(wc -l < "$(RESULTS)/hiring-companies.ndjson") weeks)"
	else
		echo "preview: no $(RESULTS)/hiring-companies.ndjson (run: uv run ajoa-kit companies-snapshot)"
	fi
	echo "serving $$site -> http://localhost:$${PORT:-8000}/"
	uv run python -m http.server "$${PORT:-8000}" --bind 127.0.0.1 --directory "$$site"

ui_check: ## Headless-browser smoke for the dashboard (CSP/render/console); borrows POLYFETCH_DIR's patchright
	uv run --directory "$${POLYFETCH_DIR:-../polyfetch-scrape}" python "$(CURDIR)/scripts/ui_check.py"

ui_e2e: ## Full dashboard e2e (local hard gate + remote best-effort; viewports/device/themes/clicks); borrows POLYFETCH_DIR's patchright
	uv run --directory "$${POLYFETCH_DIR:-../polyfetch-scrape}" python "$(CURDIR)/scripts/ui_e2e.py"

ui_shots: ## Regenerate the README screencast GIFs (light+dark) via headless capture; borrows POLYFETCH_DIR's patchright + Pillow
	uv run --directory "$${POLYFETCH_DIR:-../polyfetch-scrape}" --with pillow python "$(CURDIR)/scripts/ui_shots.py"

# The publishable aggregate series (#210 allowlist + #188 monthly + plan-006 hiring): keyword
# trends/{,-daily,-monthly} and geo×field hiring-{weekly,daily,monthly} — all aggregate, no PII, no
# company names. Weekly keyword trends are required (the "did you run trend-snapshot" guard); every
# other file is added only when present. One definition feeds the add loop, the shrink guard, the
# fail-closed boundary guard and the echo below — extend it here only. NEVER add a company-named
# file: results/hiring-companies.ndjson stays local (the boundary guard would refuse it anyway).
TRENDS_PUBLISH := public-data/trends.ndjson public-data/trends-daily.ndjson public-data/trends-monthly.ndjson public-data/hiring-weekly.ndjson public-data/hiring-daily.ndjson public-data/hiring-monthly.ndjson

trends_data: ## Push $(TRENDS_PUBLISH) to the `data` branch (real trends for the live dashboard)
	test -f public-data/trends.ndjson || { echo "no public-data/trends.ndjson yet — run: uv run ajoa-kit trend-snapshot"; exit 2; }
	# The nightly run publishes. A local push could carry a private vocabulary (AJOA_CONFIG_DIR), so it
	# needs an explicit TRENDS_LOCAL=1.
	if [ -z "$${GITHUB_ACTIONS:-}" ] && [ -z "$${TRENDS_LOCAL:-}" ]; then
		echo "trends_data: refusing a local push — the nightly run publishes these files (TRENDS_LOCAL=1 to override)"
		exit 1
	fi
	# Shrink guard (#249 slice D): refuse to overwrite the data branch with a SMALLER (or locally
	# absent) series — a silently-failed restore would otherwise wipe accumulated history on the
	# force-push (how the pre-#210 weekly history was lost). One NDJSON line == one bucket.
	# TRENDS_FORCE=1 skips the guard for an intentional prune.
	# Both guards compare with the live branch, so a failed fetch stops here and a deleted branch
	# must not leave its old names allowed.
	rc=0; git ls-remote --exit-code origin refs/heads/data >/dev/null || rc=$$?
	case $$rc in
		0) git fetch -q origin +refs/heads/data:refs/remotes/origin/data || exit 1 ;;
		2) git update-ref -d refs/remotes/origin/data ;;
		*) echo "trends_data: refusing — cannot read the data branch"; exit 1 ;;
	esac
	for f in $(TRENDS_PUBLISH); do
		old="$$(git show "origin/data:$$f" 2>/dev/null | wc -l)"
		new="$$(test -f "$$f" && wc -l < "$$f" || echo 0)"
		if [ -z "$${TRENDS_FORCE:-}" ] && [ "$$new" -lt "$$old" ]; then
			echo "trends_data: refusing push — $$f would shrink $$old -> $$new buckets (TRENDS_FORCE=1 to override)"
			exit 1
		fi
	done
	# Content guard: only known keyword or place-and-field counts. Runs after the fetch above, because
	# names that are already public on the data branch stay allowed.
	python3 scripts/check_trends.py $(TRENDS_PUBLISH)
	# Aggregate trend files committed in a throwaway index (never touches the working tree), force-pushed
	# to the data branch; the dashboard fetches them at runtime via raw.githubusercontent.com. Only the
	# keyword-only {week,counts}/{date,counts}/{month,counts} files are added — no JD content can ride along.
	export GIT_INDEX_FILE="$$(mktemp -u)"
	git read-tree --empty
	for f in $(TRENDS_PUBLISH); do test -f "$$f" && git add -f "$$f" || true; done
	tree="$$(git write-tree)"
	# Boundary guard (#210): the pushed tree may contain ONLY the allowlisted aggregate files — abort
	# before push if any other path slipped in (structural defense for the PII boundary). Fail-closed:
	# an empty allowlist variable matches nothing and refuses every path.
	for f in $$(git ls-tree -r --name-only "$$tree"); do
		case " $(TRENDS_PUBLISH) " in
			*" $$f "*) ;;
			*) echo "trends_data: refusing to push unexpected path: $$f"; exit 1 ;;
		esac
	done
	commit="$$(git -c commit.gpgsign=false commit-tree "$$tree" -m "data: update trends")"
	git push -f origin "$$commit:refs/heads/data"
	echo "pushed $(TRENDS_PUBLISH) (where present) -> data branch ($$commit)"

# MARK: Changelog & release

changelog_new: ## Create + stage a new changelog fragment (scriv)
	uv run scriv create --add

changelog_preview: ## Preview the assembled release entry (scriv)
	uv run scriv print

changelog_release: ## Collect fragments into CHANGELOG.md: make changelog_release VERSION=X.Y.Z
	test -n "$(VERSION)" || { echo "usage: make changelog_release VERSION=X.Y.Z"; exit 2; }
	uv run scriv collect --version "$(VERSION)"

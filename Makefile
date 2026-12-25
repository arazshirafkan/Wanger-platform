.PHONY: setup dev check test contract live e2e
setup:            ## install everything
	cd backend && uv sync
	cd sdks/python && uv sync
	cd sdks/typescript && npm ci
	cd dashboard && npm ci
dev:              ## database must run (docker compose up -d postgres)
	cd backend && uv run wanger-platform migrate && uv run wanger-platform seed && uv run wanger-platform serve --reload
check:            ## formatting, lint and types
	cd backend && uv run ruff format --check . && uv run ruff check . && uv run mypy
	cd sdks/python && uv run ruff format --check . && uv run ruff check . && uv run mypy
	cd sdks/typescript && npm run check
	cd dashboard && npm run check
test:             ## needs WP_TEST_DATABASE_URL or the default local database
	cd backend && uv run pytest -q -n 4
	cd sdks/python && uv run pytest -q
	cd sdks/typescript && npm test
	cd dashboard && npm test
live:             ## the TypeScript SDK against the real platform; WP_DATABASE_URL must name an empty database
	cd sdks/typescript && npm run test:live
contract:         ## after changing the API
	cd backend && uv run wanger-platform openapi > ../contracts/openapi.json
	cd sdks/typescript && npm run generate
e2e:              ## the product in a real browser; WP_DATABASE_URL must name an empty database
	cd dashboard && VITE_PLATFORM_URL=http://localhost:8000 npm run build && node e2e/dashboard.e2e.mjs

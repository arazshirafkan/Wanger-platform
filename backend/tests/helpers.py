"""A small world to test in: people with browsers, product services with keys, and the worker."""

from __future__ import annotations

import re
import uuid
from datetime import timedelta
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
from fastapi import FastAPI
from sqlalchemy import text, update

from wanger_platform.core import jobs
from wanger_platform.core.clock import now
from wanger_platform.core.db import session_scope
from wanger_platform.core.models import Job
from wanger_platform.core.scopes import SERVICE_SCOPES, USER_SCOPES
from wanger_platform.core.security import hash_password, new_token, pkce_challenge
from wanger_platform.modules.connect import api as connect
from wanger_platform.modules.identity import api as identity
from wanger_platform.modules.identity.models import User
from wanger_platform.seed import DASHBOARD_CLIENT

ORIGIN = "http://platform.test"
PASSWORD = "correct horse 9 battery"
_HASH = hash_password(PASSWORD)


def code_of(response: httpx.Response) -> str:
    return str(response.json()["error"]["code"])


def field(html: str, name: str) -> str:
    found = re.search(rf'name="{name}" value="([^"]*)"', html)
    assert found, f"no field {name} in the page"
    return found[1].replace("&amp;", "&")


class Browser(httpx.AsyncClient):
    """Keeps cookies and submits forms, like a person would."""

    def __init__(self, app: FastAPI, ip: str = "198.51.100.7") -> None:
        super().__init__(transport=httpx.ASGITransport(app, client=(ip, 1)), base_url=ORIGIN)

    async def submit(self, page: str, action: str | None = None, **fields: str) -> httpx.Response:
        form = await self.get(page)
        assert form.status_code == 200, form.text
        # Browsers hide the origin of a form when its page asked for no referrer.
        origin = "null" if form.headers["referrer-policy"] == "no-referrer" else ORIGIN
        return await self.post(
            action or page.split("?")[0],
            data={"csrf": field(form.text, "csrf"), **fields},
            headers={"Origin": origin},
        )

    async def log_in(self, email: str, password: str = PASSWORD) -> httpx.Response:
        return await self.submit("/login", email=email, password=password, next="")


class Actor:
    """Calls the API with one credential."""

    def __init__(self, client: httpx.AsyncClient, token: str) -> None:
        self.client, self.token = client, token

    async def __call__(self, method: str, path: str, expect: int = 200, **kwargs: Any) -> Any:
        headers = {"Authorization": f"Bearer {self.token}"}
        response = await self.client.request(method, path, headers=headers, **kwargs)
        assert response.status_code == expect, f"{method} {path}: {response.status_code} {response.text}"
        return (
            response.json() if response.content and "json" in response.headers["content-type"] else response
        )

    async def refused(self, status: int, code: str, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        error = (await self(method, path, status, **kwargs))["error"]
        assert error["code"] == code, error
        return dict(error["details"])


class Person(Actor):
    def __init__(
        self, world: World, user_id: uuid.UUID, email: str, browser: Browser, tokens: dict[str, Any]
    ):
        super().__init__(world.http, tokens["access_token"])
        self.world, self.id, self.email, self.browser, self.tokens = world, user_id, email, browser, tokens

    async def in_product(self, product: str, scope: str | None = None) -> Person:
        """The same person signed in to a product's own client."""
        client_id = await self.world.product_client(product)
        scope = scope or " ".join(s for s in USER_SCOPES if s != "admin")
        tokens = await self.world.authorize(
            self.browser, client_id, f"https://{product}.test/callback", scope
        )
        return Person(self.world, self.id, self.email, self.browser, tokens)


class World:
    def __init__(self, app: FastAPI) -> None:
        self.app = app
        self.http = httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url=ORIGIN)
        self._browsers: list[Browser] = []
        self._clients: dict[str, str] = {}

    async def __aenter__(self) -> World:
        return self

    async def __aexit__(self, *_: object) -> None:
        for client in (self.http, *self._browsers):
            await client.aclose()

    def browser(self, ip: str = "198.51.100.7") -> Browser:
        browser = Browser(self.app, ip)
        self._browsers.append(browser)
        return browser

    async def work(self, rounds: int = 6) -> None:
        """Run everything that is due, including jobs that jobs create."""
        for _ in range(rounds):
            if not await jobs.run_due(100):
                return

    async def later(self, **delta: float) -> None:
        """Move all waiting jobs closer by this much, then work."""
        async with session_scope() as session:
            await session.execute(
                update(Job).where(Job.status == "pending").values(run_at=Job.run_at - timedelta(**delta))
            )
            await session.commit()
        await self.work()

    async def sql(self, statement: str, **values: Any) -> list[Any]:
        async with session_scope() as session:
            result = await session.execute(text(statement), values)
            rows = list(result.all()) if result.returns_rows else []  # type: ignore[attr-defined]
            await session.commit()
            return rows

    async def product_client(self, product: str) -> str:
        if product not in self._clients:
            async with session_scope() as session:
                client, _ = await identity.create_client(
                    session,
                    product=product,
                    name=product,
                    kind="public",
                    redirect_uris=[f"https://{product}.test/callback"],
                    post_logout_redirect_uris=[],
                    scopes=sorted(set(USER_SCOPES) - {"admin"}),
                    first_party=True,
                )
                await session.commit()
                self._clients[product] = client.id
        return self._clients[product]

    async def authorize(
        self, browser: Browser, client_id: str, redirect_uri: str, scope: str
    ) -> dict[str, Any]:
        verifier = new_token()
        response = await browser.get(
            "/oauth/authorize",
            params={
                "client_id": client_id,
                "redirect_uri": redirect_uri,
                "response_type": "code",
                "scope": scope,
                "state": "s1",
                "code_challenge": pkce_challenge(verifier),
                "code_challenge_method": "S256",
            },
        )
        assert response.status_code == 303, response.text
        answer = parse_qs(urlsplit(response.headers["location"]).query)
        assert answer.get("state") == ["s1"] and "code" in answer, response.headers["location"]
        tokens = await browser.post(
            "/oauth/token",
            data={
                "grant_type": "authorization_code",
                "client_id": client_id,
                "redirect_uri": redirect_uri,
                "code": answer["code"][0],
                "code_verifier": verifier,
            },
        )
        assert tokens.status_code == 200, tokens.text
        return dict(tokens.json())

    async def person(self, email: str | None = None, name: str = "Sara", locale: str = "fa") -> Person:
        email = email or f"u{uuid.uuid4().hex[:10]}@example.com"
        async with session_scope() as session:
            user = User(
                email=email,
                email_verified_at=now(),
                password_hash=_HASH,
                display_name=name,
                locale=locale,
            )
            session.add(user)
            await session.commit()
        browser = self.browser()
        response = await browser.log_in(email)
        assert response.status_code == 200, response.text
        tokens = await self.authorize(
            browser, DASHBOARD_CLIENT, "http://dashboard.test/callback", " ".join(USER_SCOPES)
        )
        return Person(self, user.id, email, browser, tokens)

    async def owner(self) -> Person:
        return await self.person("owner@example.com", "Owner")

    async def staff(self, role: str, product: str | None = None) -> Person:
        person = await self.person()
        await self.sql(
            "INSERT INTO identity.role_assignments (id, user_id, role, product_slug) VALUES (:i, :u, :r, :p)",
            i=uuid.uuid4(),
            u=person.id,
            r=role,
            p=product,
        )
        return person

    async def service(self, product: str, *scopes: str, environment: str = "live") -> Actor:
        async with session_scope() as session:
            _, raw = await connect.create_key(
                session,
                product=product,
                name="test",
                scopes=list(scopes or SERVICE_SCOPES),
                environment=environment,
                created_by=None,
            )
            await session.commit()
        return Actor(self.http, raw)

    async def member(self, product: str, **kwargs: Any) -> Person:
        person = await self.person(**kwargs)
        await self.join(person, product)
        return person

    async def join(self, person: Person, product: str) -> None:
        await self.sql(
            "INSERT INTO identity.product_memberships (user_id, product_slug) VALUES (:u, :p)",
            u=person.id,
            p=product,
        )

    async def plan(
        self, code: str, monthly_credits: int = 0, features: list[dict[str, Any]] | None = None
    ) -> None:
        await self.sql(
            "UPDATE billing.plans SET monthly_credits = :c WHERE code = :p", c=monthly_credits, p=code
        )
        for f in features or []:
            row = {"product_slug": "*", "enabled": True, "limit_value": None, "period": "none", **f}
            await self.sql(
                "INSERT INTO billing.plan_features (plan_code, product_slug, feature, enabled, limit_value, period) "
                "VALUES (:plan, :product_slug, :feature, :enabled, :limit_value, :period)",
                plan=code,
                **row,
            )

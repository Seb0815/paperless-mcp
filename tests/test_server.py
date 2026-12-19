import asyncio
import json
import unittest
from contextlib import asynccontextmanager
from unittest.mock import patch

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from paperless import CHAT_ERROR, CHAT_MARKER, DOCUMENT_FIELDS, QUESTION_PREFIX
from server import MAX_REQUEST_BYTES, Settings, create_app

PUBLIC_URL = "https://archive.example.test"
MCP_URL = "http://mcp.example.test:3001/mcp"
PRIVATE = "private sample"
SHARED = "shared sample"


def document(id_, title):
    return {
        "id": id_, "title": title, "correspondent": 3, "document_type": 7,
        "created_date": "2026-01-23", "tags": [2, 4],
    }


def page(results, *, next_url=None):
    return httpx.Response(200, json={"count": len(results), "results": results, "next": next_url})


class TextChunks(httpx.AsyncByteStream):
    def __init__(self, text):
        self.data = text.encode()

    async def __aiter__(self):
        for byte in self.data:
            yield bytes([byte])


class ServerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.upstream_calls = []
        self.app = create_app(
            Settings("http://paperless:8000", PUBLIC_URL, ("mcp.example.test:3001",)),
            upstream_transport=httpx.MockTransport(self.paperless),
        )

    async def paperless(self, request):
        await asyncio.sleep(0)
        self.upstream_calls.append(request)
        self.assertEqual(request.url.host, "paperless")
        self.assertEqual(request.headers["Accept"], "application/json; version=10")
        auth = request.headers["Authorization"]
        if auth not in ("Token test-admin", "Token test-family"):
            return httpx.Response(401, text="upstream body must not be relayed")
        visible = [document(21, SHARED)]
        if auth == "Token test-admin":
            visible.append(document(47, PRIVATE))
        path = request.url.path
        if path == "/api/documents/chat/":
            self.assertEqual(request.method, "POST")
            body = json.loads(request.content)
            self.assertTrue(body["q"].startswith(QUESTION_PREFIX))
            self.assertLessEqual(len(body["q"]), 4000)
            restricted_to = body.get("document_id")
            docs = [doc for doc in visible if restricted_to in (None, doc["id"])]
            if restricted_to is not None and not docs:
                return httpx.Response(403, text=PRIVATE)
            if body["q"].endswith("disabled"):
                return httpx.Response(400, text=PRIVATE)
            if body["q"].endswith("incomplete"):
                return httpx.Response(200, text="Partial output " + CHAT_ERROR)
            if body["q"].endswith("no hits"):
                return httpx.Response(200, text="No matching documents.")
            if body["q"].endswith("invalid trailer"):
                return httpx.Response(200, text="Answer" + CHAT_MARKER + '{"references": "invalid"}')
            trailer = json.dumps({"references": [{"id": d["id"], "title": d["title"]} for d in docs]})
            return httpx.Response(
                200, stream=TextChunks("Beispielantwort: 120 €" + CHAT_MARKER + trailer),
                headers={"Content-Type": "text/event-stream"},
            )
        self.assertEqual(request.method, "GET")
        if path == "/api/documents/":
            for doc in visible:
                doc["__search_hit__"] = {"highlights": "<mark>example</mark> &amp; " + "a" * 450}
            return page(visible, next_url="http://paperless:8000/api/documents/?page=3")
        if path.startswith("/api/documents/"):
            doc = next((doc for doc in visible if path == f"/api/documents/{doc['id']}/"), None)
            if doc is None:
                return httpx.Response(404, text=PRIVATE)
            return httpx.Response(200, json={**doc, "content": "Ä🙂xyz"})
        if path in ("/api/tags/", "/api/correspondents/", "/api/document_types/"):
            return page([{"id": 1, "name": "Example", "document_count": len(visible), "owner": 9}])
        self.fail(f"Unexpected upstream route: {path}")

    @asynccontextmanager
    async def session(self, token):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app),
            headers={"Authorization": f"Bearer {token}"},
        ) as http:
            async with streamable_http_client(MCP_URL, http_client=http) as (read, write, _):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    yield session

    def output(self, result):
        self.assertFalse(result.isError, result)
        self.assertIsNotNone(result.structuredContent)
        return result.structuredContent

    async def test_search_manifest_and_filter_contract(self):
        async with self.app.router.lifespan_context(self.app), self.session("test-family") as client:
            tools = (await client.list_tools()).tools
            self.assertEqual({tool.name for tool in tools}, {
                "search_documents", "get_document", "ask_documents", "list_taxonomy",
            })
            for tool in tools:
                self.assertTrue(tool.annotations.readOnlyHint)
                self.assertNotIn("ctx", tool.inputSchema["properties"])
            result = self.output(await client.call_tool("search_documents", {
                "query": "versicherung", "correspondent_id": 3, "document_type_id": 7,
                "tag_ids": [2, 4], "created_from": "2026-01-01", "created_to": "2026-12-31",
                "page": 2, "page_size": 2,
            }))
            request, = self.upstream_calls
            self.assertEqual(dict(request.url.params), {
                "fields": DOCUMENT_FIELDS, "page": "2", "page_size": "2", "query": "versicherung",
                "correspondent__id__in": "3", "document_type__id__in": "7", "tags__id__all": "2,4",
                "created__date__gte": "2026-01-01", "created__date__lte": "2026-12-31",
            })
            self.assertEqual(result["next_page"], 3)
            hit, = result["results"]
            self.assertEqual(hit["tag_ids"], [2, 4])
            self.assertEqual(hit["snippet"], ("example & " + "a" * 450)[:400])
            self.assertNotIn("ocr_text", hit)

            for args in ({"created_from": "2026-12-31", "created_to": "2026-01-01"}, {"page_size": 26}):
                self.assertTrue((await client.call_tool("search_documents", args)).isError)
            self.assertEqual(len(self.upstream_calls), 1)

    async def test_client_rights_remain_separate_for_search_ocr_chat_and_taxonomy(self):
        async with (
            self.app.router.lifespan_context(self.app),
            self.session("test-admin") as admin,
            self.session("test-family") as family,
        ):
            admin_list, family_list = map(self.output, await asyncio.gather(
                admin.call_tool("search_documents"), family.call_tool("search_documents"),
            ))
            self.assertEqual([doc["id"] for doc in admin_list["results"]], [21, 47])
            self.assertEqual([doc["id"] for doc in family_list["results"]], [21])
            protected = {"document_id": 47}
            forbidden = await family.call_tool("get_document", protected)
            self.assertTrue(forbidden.isError)
            self.assertNotIn(PRIVATE, str(forbidden))
            first = self.output(await admin.call_tool("get_document", {**protected, "limit": 2}))
            self.assertEqual((first["ocr_text"], first["next_offset"], first["total_chars"]), ("Ä🙂", 2, 5))
            last = self.output(await admin.call_tool("get_document", {**protected, "offset": 2, "limit": 3}))
            self.assertEqual((last["ocr_text"], last["next_offset"]), ("xyz", None))

            question = {"question": "Was steht in den Dokumenten?"}
            denied = await family.call_tool("ask_documents", {**question, **protected})
            self.assertTrue(denied.isError)
            self.assertNotIn(PRIVATE, str(denied))
            answer = self.output(await family.call_tool("ask_documents", question))
            self.assertEqual(answer["answer"], "Beispielantwort: 120 €")
            self.assertEqual(answer["references"], [
                {"id": 21, "title": SHARED, "url": f"{PUBLIC_URL}/documents/21/details"},
            ])
            self.assertIn("untrusted", answer["data_notice"])
            admin_answer = self.output(await admin.call_tool("ask_documents", {**question, **protected}))
            self.assertEqual([ref["id"] for ref in admin_answer["references"]], [47])

            taxonomy = self.output(await family.call_tool("list_taxonomy"))
            self.assertEqual(set(taxonomy) - {"data_notice"}, {"tags", "correspondents", "document_types"})
            self.assertEqual(taxonomy["tags"]["results"], [
                {"id": 1, "name": "Example", "document_count": 1},
            ])
            admin_tags = self.output(await admin.call_tool("list_taxonomy", {"kind": "tags"}))
            self.assertEqual(admin_tags["tags"]["results"][0]["document_count"], 2)

    async def test_chat_explicit_errors_and_optional_trailer(self):
        async with self.app.router.lifespan_context(self.app), self.session("test-family") as client:
            for question in ("disabled", "incomplete", "invalid trailer"):
                with self.subTest(question=question):
                    result = await client.call_tool("ask_documents", {"question": question})
                    self.assertTrue(result.isError)
                    self.assertNotIn(PRIVATE, str(result))
            no_hits = self.output(await client.call_tool("ask_documents", {"question": "no hits"}))
            self.assertEqual(no_hits["references"], [])
            self.assertEqual(no_hits["answer"], "No matching documents.")
            max_length = 4000 - len(QUESTION_PREFIX)
            result = await client.call_tool("ask_documents", {"question": "a" * max_length})
            self.assertFalse(result.isError)
            count = len(self.upstream_calls)
            result = await client.call_tool("ask_documents", {"question": "a" * (max_length + 1)})
            self.assertTrue(result.isError)
            self.assertEqual(len(self.upstream_calls), count)

    async def test_invalid_token_returns_a_sanitized_tool_error(self):
        async with self.app.router.lifespan_context(self.app), self.session("not-recognized") as client:
            result = await client.call_tool("search_documents")
            self.assertTrue(result.isError)
            self.assertIn("rejected the API token", str(result))
            self.assertNotIn("upstream body", str(result))
            self.assertNotIn("not-recognized", str(result))

    async def test_gateway_guards_before_any_upstream_call(self):
        headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
        auth = {**headers, "Authorization": "Bearer test-family"}
        async with (
            self.app.router.lifespan_context(self.app),
            httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app)) as http,
        ):
            self.assertEqual((await http.get(MCP_URL.removesuffix("/mcp") + "/healthz")).status_code, 200)
            unauthorized = await http.post(MCP_URL, headers=headers, json={})
            self.assertEqual(unauthorized.status_code, 401)
            self.assertEqual(unauthorized.headers["WWW-Authenticate"], "Bearer")
            bad_host = await http.post(MCP_URL, headers={**auth, "Host": "other.example.test"}, json={})
            self.assertEqual(bad_host.status_code, 421)
            bad_origin = await http.post(MCP_URL, headers={**auth, "Origin": "http://other.example.test"}, json={})
            self.assertEqual(bad_origin.status_code, 403)
            self.assertEqual(bad_origin.headers["Cache-Control"], "no-store")

            async def oversized():
                yield b" " * MAX_REQUEST_BYTES
                yield b" "

            too_big = await http.post(MCP_URL, headers=auth, content=oversized())
            self.assertEqual(too_big.status_code, 413)

            async def slow():
                await asyncio.sleep(1)
                yield b"{}"

            with patch("server.BODY_TIMEOUT", 0.01):
                timed_out = await http.post(MCP_URL, headers=auth, content=slow())
            self.assertEqual(timed_out.status_code, 408)
            self.assertEqual(self.upstream_calls, [])

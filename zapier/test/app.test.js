"use strict";
/** Runs without installing anything: `z` is a stand-in for what Zapier gives the app. */
const assert = require("node:assert/strict");
const { beforeEach, test } = require("node:test");
const app = require("..");

let sent;
const z = (data = {}) => ({
  request: async (request) => { sent.push(request); return { data }; },
  errors: {
    Error: class extends Error { constructor(message, code, status) { super(message); Object.assign(this, { code, status }); } },
    ThrottledError: class extends Error { constructor(message, delay) { super(message); this.delay = delay; } },
  },
});

beforeEach(() => { sent = []; process.env.BASE_URL = "https://site.example/"; });

test("every trigger subscribes, stops and lists with its own event", async () => {
  assert.equal(Object.keys(app.triggers).length, 10);
  for (const [key, { operation }] of Object.entries(app.triggers)) {
    sent = [];
    assert.deepEqual(await operation.performSubscribe(z({ id: "h1" }), { targetUrl: "https://hooks.zapier.com/1" }), { id: "h1" });
    await operation.performUnsubscribe(z(), { subscribeData: { id: "h1" } });
    await operation.performList(z([]));
    assert.deepEqual(sent, [
      { url: "https://site.example/api/v1/zapier/hooks", method: "POST", body: { event: key, target_url: "https://hooks.zapier.com/1" } },
      { url: "https://site.example/api/v1/zapier/hooks/h1", method: "DELETE" },
      { url: `https://site.example/api/v1/zapier/samples/${key}` },
    ]);
    assert.deepEqual(operation.perform(z(), { cleanedRequest: { id: "1" } }), [{ id: "1" }]);
    assert.ok(operation.sample.id);
  }
});

test("only fields that were filled in, and that the app offers, are sent", async () => {
  await app.creates.lead.operation.perform(z(), { inputData: { title: "Deep clean", name: "Avery", phone: "", email: undefined, other: "x" } });
  assert.deepEqual(sent, [{ url: "https://site.example/api/v1/zapier/leads", method: "POST", body: { title: "Deep clean", name: "Avery" } }]);
});

test("the key goes to our own server and nowhere else", () => {
  const [addKey] = app.beforeRequest;
  const headers = (url) => addKey({ url, headers: {} }, z(), { authData: { key: " zk_1 " } }).headers;
  assert.deepEqual(headers("https://site.example/api/v1/zapier/me"), { Authorization: "Bearer zk_1" });
  for (const url of ["https://site.example.evil.example/api/v1/zapier/me", "https://other.example/", "https://site.example/api/v1/customers"]) assert.deepEqual(headers(url), {});
});

test("a refusal says what is wrong in plain words", () => {
  const [explain] = app.afterResponse;
  const answer = (status, content) => () => explain({ status, content }, z());
  const body = JSON.stringify({ code: "validation_failed", detail: "Some fields are invalid.", errors: [{ field: ["body", "phone"], message: "Not a number" }] });
  assert.throws(answer(422, body), { message: "Some fields are invalid. phone: Not a number", status: 422 });
  assert.throws(answer(401, "{}"), /That key doesn't work/);
  assert.throws(answer(429, "{}"), { delay: 60 });
  assert.throws(answer(502, "<html>"), /didn't answer properly/);
  assert.equal(explain({ status: 200 }, z()).status, 200);
});

test("without an address nothing is asked of anyone", async () => {
  delete process.env.BASE_URL;
  await assert.rejects(async () => app.authentication.test(z()), /BASE_URL/);
  assert.deepEqual(sent, []);
});

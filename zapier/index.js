"use strict";
/** The app Zapier runs. It holds no secrets: each person's key is entered in Zapier, and the server decides what a key opens. */
const events = require("./events.json");
const samples = require("./samples.json");
const { version } = require("./package.json");

/** Set with `zapier-platform env:set`, so that the address of a real site isn't in this repository. */
const api = (path) => {
  const base = process.env.BASE_URL;
  if (!base) throw new Error("BASE_URL isn't set for this version of the app.");
  return `${base.replace(/\/+$/, "")}/api/v1/zapier/${path}`;
};

const addKey = (request, z, bundle) => {
  // Only to our own server, whatever a request is for.
  if (bundle.authData?.key && request.url.startsWith(api(""))) request.headers.Authorization = `Bearer ${bundle.authData.key.trim()}`;
  return request;
};

/** The server's own words about what is wrong, instead of a page of JSON. */
const explain = (response, z) => {
  if (response.status < 400) return response;
  let said = {};
  try { said = JSON.parse(response.content); } catch { /* not from the app itself */ }
  if (response.status === 401) throw new z.errors.Error("That key doesn't work. Make a new one on the Integrations page.", "AuthenticationError", 401);
  if (response.status === 429) throw new z.errors.ThrottledError("Too many requests at once.", 60);
  const fields = (said.errors ?? []).map((e) => `${e.field.filter((part) => part !== "body").join(".")}: ${e.message}`).join("; ");
  throw new z.errors.Error([said.detail ?? "The site didn't answer properly.", fields].filter(Boolean).join(" "), said.code ?? "error", response.status);
};

const kinds = {
  Customer: samples.customer, Lead: { ...samples.lead, ...samples.of_customer }, Appointment: { ...samples.appointment, ...samples.of_customer },
  Quote: { ...samples.document, number: "Q-0001", status: "accepted", ...samples.of_customer }, Invoice: { ...samples.document, ...samples.of_customer },
  Message: { ...samples.message, ...samples.of_customer }, Task: { ...samples.task, ...samples.of_customer },
};

const trigger = (key, { noun, label, description }) => ({
  key, noun,
  display: { label, description },
  operation: {
    type: "hook",
    performSubscribe: async (z, bundle) =>
      (await z.request({ url: api("hooks"), method: "POST", body: { event: key, target_url: bundle.targetUrl } })).data,
    performUnsubscribe: async (z, bundle) => {
      await z.request({ url: api(`hooks/${bundle.subscribeData.id}`), method: "DELETE" });
      return {};
    },
    perform: (z, bundle) => [bundle.cleanedRequest],
    performList: async (z) => (await z.request({ url: api(`samples/${key}`) })).data,
    sample: kinds[noun],
  },
});

const contact = [
  { key: "name", label: "Name", type: "string", required: true },
  { key: "phone", label: "Phone", type: "string", helpText: "A customer who already has this phone number is used, not added again." },
  { key: "email", label: "Email", type: "string", helpText: "A customer who already has this email address is used, not added again." },
  { key: "address", label: "Address", type: "string" },
];

const add = (key, noun, description, path, inputFields, sample) => ({
  key, noun,
  display: { label: `Add ${noun}`, description },
  operation: {
    inputFields,
    perform: async (z, bundle) => {
      const body = Object.fromEntries(inputFields.map((f) => [f.key, bundle.inputData[f.key]]).filter(([, value]) => value));
      return (await z.request({ url: api(path), method: "POST", body })).data;
    },
    sample,
  },
});

module.exports = {
  version,
  platformVersion: "19.4.0",
  authentication: {
    type: "custom",
    fields: [{
      key: "key", label: "Key", type: "password", required: true,
      helpText: "In the app, open Integrations and choose Connect Zapier. The key is shown once.",
    }],
    test: async (z) => (await z.request({ url: api("me") })).data,
    connectionLabel: "{{name}}",
  },
  beforeRequest: [addKey],
  afterResponse: [explain],
  triggers: Object.fromEntries(Object.entries(events).map(([key, event]) => [key, trigger(key, event)])),
  creates: {
    customer: add("customer", "Customer", "Adds a customer, or finds the one with this phone or email.", "customers", contact, { ...samples.customer, new: true }),
    lead: add("lead", "Lead", "Adds a lead for a customer, who is added too if new.", "leads",
      [{ key: "title", label: "What They Want", type: "string", required: true }, ...contact], kinds.Lead),
    task: add("task", "Task", "Adds a task to your list.", "tasks", [
      { key: "title", label: "Task", type: "string", required: true },
      { key: "notes", label: "Notes", type: "text" },
      { key: "due_at", label: "Due", type: "datetime" },
    ], kinds.Task),
  },
};

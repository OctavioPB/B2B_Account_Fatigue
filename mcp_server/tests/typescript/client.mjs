// Uses the server with the official TypeScript SDK. Prints one JSON object.
//   node client.mjs <address> <access token>
import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StreamableHTTPClientTransport } from "@modelcontextprotocol/sdk/client/streamableHttp.js";

const [address, token] = process.argv.slice(2);
const client = new Client({ name: "typescript-agent", version: "1.0.0" });
await client.connect(
  new StreamableHTTPClientTransport(new URL(address), {
    requestInit: { headers: { Authorization: `Bearer ${token}` } },
  }),
);
const { tools } = await client.listTools();
const contact = { account: "acme.com", channel: "EMAIL", purpose: "DEAL" };
const answers = await Promise.all(
  Array.from({ length: 8 }, (_, i) =>
    client.callTool({ name: "reserve_contact", arguments: { ...contact, idempotency_key: `ts${i}` } }),
  ),
);
const decisions = answers.map((a) => a.structuredContent.decision);
await client.close();
console.log(JSON.stringify({ tools: tools.map((t) => t.name).sort(), decisions }));

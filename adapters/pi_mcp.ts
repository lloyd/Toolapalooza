// A pi extension: every tool of every MCP server named in $TPZ_MCP becomes a pi tool.
// pi has no MCP of its own; this is the plainest bridge, one pi tool per MCP tool, nothing ranked or hidden.
// $TPZ_MCP is a JSON list of {name, mcp}. Tools are named <server>__<tool>, cut to 64 characters.
import { createHash } from "node:crypto";

async function rpc(url: string, method: string, params: unknown) {
	const r = await fetch(url, {
		method: "POST",
		headers: { "content-type": "application/json", accept: "application/json" },
		body: JSON.stringify({ jsonrpc: "2.0", id: 1, method, params }),
	});
	const reply = await r.json();
	if (reply.error) throw new Error(reply.error.message);
	return reply.result;
}

function named(server: string, tool: string) {
	const name = `${server}__${tool}`.replace(/[^a-zA-Z0-9_-]/g, "_");
	if (name.length <= 64) return name;
	return name.slice(0, 55) + "_" + createHash("sha1").update(name).digest("hex").slice(0, 8);
}

export default async function (pi: any) {
	const servers = JSON.parse(process.env.TPZ_MCP || "[]");
	let count = 0;
	for (const s of servers) {
		await rpc(s.mcp, "initialize", { protocolVersion: "2025-06-18", capabilities: {}, clientInfo: { name: "pi", version: "0" } });
		let cursor: string | undefined;
		do {
			const page = await rpc(s.mcp, "tools/list", cursor ? { cursor } : {});
			for (const t of page.tools) {
				count++;
				pi.registerTool({
					name: named(s.name, t.name),
					label: `${s.name} ${t.name}`,
					description: t.description || "",
					parameters: t.inputSchema || { type: "object", properties: {} },
					async execute(_id: string, params: unknown) {
						const out = await rpc(s.mcp, "tools/call", { name: t.name, arguments: params || {} });
						const text = (out.content || []).map((c: any) => c.text || "").join("\n");
						if (out.isError) throw new Error(text);
						return { content: [{ type: "text", text }], details: {} };
					},
				});
			}
			cursor = page.nextCursor;
		} while (cursor);
	}
	if (process.env.TPZ_MCP_COUNT) console.error(`tpz: ${count} tools from ${servers.length} servers`);
}

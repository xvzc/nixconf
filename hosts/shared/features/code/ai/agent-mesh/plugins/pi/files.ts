import { randomUUID } from "node:crypto";
import { type Dirent, mkdirSync, renameSync, rmSync, writeFileSync } from "node:fs";
import { mkdir, readdir, readFile, rename, rm, writeFile } from "node:fs/promises";
import { dirname, join } from "node:path";
import { isUlid, makeUlid } from "./ulid.ts";

// Paths, atomic file writes, and identity persistence under $AGENT_MESH_DIR.

const DEVICE_PATTERN = /^[a-z0-9-]+$/;

export function isDeviceName(value: string): boolean {
	return DEVICE_PATTERN.test(value);
}

// Resolves the config file path: AGENT_MESH_CONFIG, else $XDG_CONFIG_HOME/agent-mesh/config.json,
// else ~/.config/agent-mesh/config.json.
export function resolveConfigPath(env: Record<string, string | undefined>, home: string): string {
	const explicit = (env.AGENT_MESH_CONFIG ?? "").trim();
	if (explicit !== "") {
		if (explicit === "~" || explicit.startsWith("~/")) return `${home}${explicit.slice(1)}`;
		return explicit;
	}
	const xdg = (env.XDG_CONFIG_HOME ?? "").trim();
	if (xdg !== "") {
		const base = xdg === "~" || xdg.startsWith("~/") ? `${home}${xdg.slice(1)}` : xdg;
		return join(base, "agent-mesh", "config.json");
	}
	return join(home, ".config", "agent-mesh", "config.json");
}

export type MeshClientConfig = { device: string; root: string };

// Reads `device` and `dir` from config.json; returns undefined when missing or invalid.
export async function loadMeshClientConfig(
	env: Record<string, string | undefined>,
	home: string,
): Promise<MeshClientConfig | undefined> {
	const raw = await readJson(resolveConfigPath(env, home));
	if (raw === null || typeof raw !== "object" || Array.isArray(raw)) return undefined;
	const obj = raw as Record<string, unknown>;
	if (typeof obj.device !== "string" || !isDeviceName(obj.device)) return undefined;
	const dir = typeof obj.dir === "string" ? obj.dir : "";
	return { device: obj.device, root: resolveRoot(dir, home) };
}

// $AGENT_MESH_DIR as the daemon resolves it: empty or unset defaults to
// $HOME/.cache/agent-mesh, and a leading `~` or `~/` expands to $HOME.
export function resolveRoot(configured: string, home: string): string {
	if (configured === "") return join(home, ".cache", "agent-mesh");
	if (configured === "~" || configured.startsWith("~/")) return `${home}${configured.slice(1)}`;
	return configured;
}

export function recordPath(root: string, device: string, agentId: string): string {
	return join(root, "agents", device, `${agentId}.json`);
}

// Keyed by process ID so the agent keeps its agent_id and started_at across /reload in the same process.
export function fallbackPath(root: string, clientPid: number): string {
	return join(root, "clients", "pi", `${clientPid}.json`);
}

// Serializes file writes in order so the 5 s mtime refresh can never overwrite `ended`.
export class WriteQueue {
	private chain: Promise<void> = Promise.resolve();
	private readonly onError: (error: unknown) => void;

	constructor(onError?: (error: unknown) => void) {
		this.onError = onError ?? (() => undefined);
	}

	enqueue(task: () => Promise<void>): Promise<void> {
		this.chain = this.chain.then(task).catch((error: unknown) => {
			this.onError(error);
		});
		return this.chain;
	}

	settled(): Promise<void> {
		return this.chain;
	}
}

// Writes to `<dir>/.tmp-<uuid>` then atomically renames into place so readers never see partial files.
export async function writeAtomic(filePath: string, text: string): Promise<void> {
	const dir = dirname(filePath);
	await mkdir(dir, { recursive: true });
	const tmp = join(dir, `.tmp-${randomUUID()}`);
	try {
		await writeFile(tmp, text, "utf8");
		await rename(tmp, filePath);
	} catch (error) {
		await rm(tmp, { force: true }).catch(() => undefined);
		throw error;
	}
}

// Synchronous atomic write fallback for `process.once("exit")` if async shutdown did not complete.
export function writeAtomicSync(filePath: string, text: string): void {
	const dir = dirname(filePath);
	mkdirSync(dir, { recursive: true });
	const tmp = join(dir, `.tmp-${randomUUID()}`);
	try {
		writeFileSync(tmp, text, "utf8");
		renameSync(tmp, filePath);
	} catch (error) {
		try {
			rmSync(tmp, { force: true });
		} catch {
			// Ignore cleanup failure during process exit.
		}
		throw error;
	}
}

// Reads a JSON file, returning undefined when missing or invalid JSON.
export async function readJson(filePath: string): Promise<unknown> {
	try {
		return JSON.parse(await readFile(filePath, "utf8"));
	} catch {
		return undefined;
	}
}

export async function readText(filePath: string): Promise<string> {
	try {
		return (await readFile(filePath, "utf8")).trim();
	} catch {
		return "";
	}
}

export async function listDir(dirPath: string): Promise<Dirent[]> {
	try {
		return await readdir(dirPath, { withFileTypes: true });
	} catch {
		return [];
	}
}

export type AgentIdentity = { agentId: string; startedAt: number };

function asIdentity(value: unknown): AgentIdentity | undefined {
	if (value === null || typeof value !== "object") return undefined;
	const { agent_id: agentId, started_at: startedAt } = value as Record<string, unknown>;
	return isUlid(agentId) && typeof startedAt === "number" ? { agentId, startedAt } : undefined;
}

// Resolves agent_id and started_at for this process: reuses `clients/pi/<pid>.json`
// if the agent record it references still belongs to this pid and is not ended; else mints a new ULID.
export async function resolveIdentity(
	root: string,
	device: string,
	clientPid: number,
	now: number,
): Promise<AgentIdentity> {
	const saved = asIdentity(await readJson(fallbackPath(root, clientPid)));
	if (saved !== undefined) {
		const record = await readJson(recordPath(root, device, saved.agentId));
		const { pid, state } = (record !== null && typeof record === "object" ? record : {}) as Record<string, unknown>;
		if (pid === clientPid && state !== "ended") return saved;
	}
	return { agentId: makeUlid(now), startedAt: now };
}

export async function saveFallback(root: string, clientPid: number, identity: AgentIdentity): Promise<void> {
	const body = JSON.stringify({ agent_id: identity.agentId, started_at: identity.startedAt });
	await writeAtomic(fallbackPath(root, clientPid), `${body}\n`);
}

export async function removeFallback(root: string, clientPid: number): Promise<void> {
	await rm(fallbackPath(root, clientPid), { force: true });
}

export function removeFallbackSync(root: string, clientPid: number): void {
	rmSync(fallbackPath(root, clientPid), { force: true });
}

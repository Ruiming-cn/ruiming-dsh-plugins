/**
 * dsh-scnu-access — host half.
 *
 * Design notes that come from the 2026-12 trial:
 *  - ONE visible Chrome for the whole session. Tool calls never open or close a
 *    window; lib/host.py owns the profile and serves it over CDP, so the human
 *    keeps looking at the same window while they log in or clear a challenge.
 *  - TWO routes, chosen per request: `carsi` (federated per publisher) and
 *    `vpn` (the WebVPN gateway rewrites the publisher URL).
 *  - A human handoff is reported as a status, never retried in a loop:
 *    `needs-login` / `needs-human` tell the model to ask the user with an
 *    option card and then call again.
 */

import { spawn } from "node:child_process";
import { existsSync } from "node:fs";
import { homedir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
const AGENT = join(HERE, "lib", "agent.py");
const DSH_HOME = (process.env.DSH_HOME || "").trim() || join(homedir(), ".dsh");

function pythonCommand() {
  const explicit = (process.env.SCNU_ACCESS_PYTHON || "").trim();
  if (explicit !== "") return { command: explicit, args: [] };

  const localAppData = (process.env.LOCALAPPDATA || "").trim();
  const installed =
    localAppData === ""
      ? ""
      : join(localAppData, "Programs", "Python", "Python312", "python.exe");
  if (installed !== "" && existsSync(installed)) return { command: installed, args: [] };

  return { command: "py", args: ["-3"] };
}

function renderJson(_args, value) {
  return [{ type: "text", text: JSON.stringify(value, null, 2) }];
}

function runAgent(request, timeoutMs, signal) {
  return new Promise((resolve, reject) => {
    const { command, args } = pythonCommand();
    const child = spawn(command, [...args, AGENT], {
      cwd: process.cwd(),
      windowsHide: true,
      stdio: ["pipe", "pipe", "pipe"],
      env: {
        ...process.env,
        DSH_HOME,
        PYTHONIOENCODING: "utf-8",
        SCNU_ACCESS_PORT: process.env.SCNU_ACCESS_PORT || "9333",
      },
    });

    let stdout = "";
    let stderr = "";
    let settled = false;

    const finish = (error, value) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      signal?.removeEventListener("abort", onAbort);
      if (error !== undefined) reject(error);
      else resolve(value);
    };

    const timer = setTimeout(() => {
      child.kill("SIGKILL");
      finish(new Error(`scnu-access timed out after ${Math.round(timeoutMs / 1000)}s`));
    }, timeoutMs);

    const onAbort = () => {
      child.kill("SIGKILL");
      finish(new Error("scnu-access call cancelled"));
    };
    if (signal?.aborted === true) onAbort();
    else signal?.addEventListener("abort", onAbort, { once: true });

    child.stdout.setEncoding("utf8");
    child.stderr.setEncoding("utf8");
    child.stdout.on("data", (chunk) => {
      stdout += chunk;
    });
    child.stderr.on("data", (chunk) => {
      stderr += chunk;
    });
    child.on("error", (error) => {
      finish(new Error(`could not start the scnu-access agent: ${error.message}`));
    });
    child.on("close", (code) => {
      const text = stdout.trim();
      if (text === "") {
        finish(
          new Error(
            `scnu-access produced no result (exit ${String(code)}): ${stderr.trim().slice(-600)}`,
          ),
        );
        return;
      }
      let parsed;
      try {
        parsed = JSON.parse(text);
      } catch (error) {
        finish(new Error(`scnu-access returned invalid JSON: ${String(error)}`));
        return;
      }
      finish(undefined, parsed);
    });

    child.stdin.end(JSON.stringify(request));
  });
}

const routeField = {
  type: "string",
  enum: ["carsi", "vpn"],
  description: "Which off-campus route to use: `carsi` (federated SSO) or `vpn` (WebVPN gateway).",
};

const paperOutput = {
  type: "object",
  properties: {
    ok: { type: "boolean" },
    status: { type: "string" },
    route: { type: "string" },
    paper: { type: "object", additionalProperties: true },
    file: { type: "object", additionalProperties: true },
    attempts: { type: "array", items: { type: "object", additionalProperties: true } },
    message: { type: "string" },
  },
  additionalProperties: true,
};

export const name = "dsh-scnu-access";
export const inject = ["tools"];

export function apply(ctx) {
  const tools = [
    {
      name: "scnu_browser_open",
      description:
        "Open a URL in the persistent visible SCNU Chrome window and report what the page shows (title, snippet, whether it is a challenge or a paywall). The window is shared and stays open between calls; this never restarts it. Use route=vpn to load the URL through the SCNU WebVPN gateway.",
      parameters: {
        type: "object",
        properties: {
          url: { type: "string", description: "Absolute http(s) URL." },
          route: { ...routeField, enum: ["carsi", "vpn", "direct"] },
          front: {
            type: "boolean",
            description: "Bring the window to the front (default true).",
          },
        },
        required: ["url"],
        additionalProperties: false,
      },
      output: { schema: paperOutput, render: renderJson },
      isConcurrencySafe: () => false,
      timeoutMs: 180_000,
      async execute(args, exec) {
        const url = String(args.url || "").trim();
        if (!/^https?:\/\//i.test(url)) throw new Error("url must start with http:// or https://");
        return runAgent(
          { op: "open", url, route: args.route || "direct", front: args.front !== false },
          150_000,
          exec.signal,
        );
      },
    },
    {
      name: "scnu_browser_state",
      description:
        "Read the current page of the persistent SCNU Chrome window without navigating: url, title, and whether the page is a bot challenge or a paywall. Cheap enough to call before deciding what to do.",
      parameters: { type: "object", properties: {}, additionalProperties: false },
      output: { schema: paperOutput, render: renderJson },
      isConcurrencySafe: () => true,
      timeoutMs: 120_000,
      async execute(_args, exec) {
        return runAgent({ op: "state" }, 90_000, exec.signal);
      },
    },
    {
      name: "scnu_browser_login",
      description:
        "Front the persistent SCNU Chrome window on the chosen route's login page and wait for the user to finish. The password is typed by the human in the real page; the plugin never reads or stores it. Returns loggedIn plus a hint. If it times out the window stays open, so the user can finish and the next call picks it up.",
      parameters: {
        type: "object",
        properties: {
          route: { ...routeField },
          timeoutMinutes: {
            type: "integer",
            minimum: 1,
            maximum: 15,
            description: "How long to wait for the human (default 6).",
          },
        },
        additionalProperties: false,
      },
      output: { schema: paperOutput, render: renderJson },
      isConcurrencySafe: () => false,
      timeoutMs: 960_000,
      async execute(args, exec) {
        const minutes = typeof args.timeoutMinutes === "number" ? args.timeoutMinutes : 6;
        return runAgent(
          { op: "login", route: args.route || "carsi", timeoutMinutes: minutes },
          (minutes + 1) * 60_000,
          exec.signal,
        );
      },
    },
    {
      name: "scnu_library_fetch",
      description:
        "Get a paper as PDF and save it under the workspace references/ directory. Give a DOI, an article URL or a title. Open access (arXiv, publisher citation_pdf_url) is tried first; then the off-campus routes in order. Route `carsi` federates through SCNU SSO, `vpn` loads the publisher through the WebVPN gateway and downloads inside the page. Returns status downloaded / needs-login / needs-human / paywalled with the attempts it made. One file per call; never batch.",
      parameters: {
        type: "object",
        properties: {
          doi: { type: "string", description: "DOI, with or without https://doi.org/." },
          url: { type: "string", description: "Article page URL." },
          title: { type: "string", description: "Paper title when no DOI/URL is known." },
          route: {
            type: "string",
            enum: ["auto", "carsi", "vpn"],
            description: "`auto` tries CARSI then VPN (default).",
          },
          outDir: {
            type: "string",
            description: "Absolute output directory; default <cwd>/references.",
          },
        },
        additionalProperties: false,
      },
      output: { schema: paperOutput, render: renderJson },
      isConcurrencySafe: () => false,
      timeoutMs: 600_000,
      async execute(args, exec) {
        const doi = typeof args.doi === "string" ? args.doi.trim() : "";
        const url = typeof args.url === "string" ? args.url.trim() : "";
        const title = typeof args.title === "string" ? args.title.trim() : "";
        if (doi === "" && url === "" && title === "") {
          throw new Error("give at least one of doi, url or title");
        }
        if (url !== "" && !/^https?:\/\//i.test(url)) {
          throw new Error("url must start with http:// or https://");
        }
        const outDir = typeof args.outDir === "string" ? args.outDir.trim() : "";
        return runAgent(
          {
            op: "fetch",
            doi: doi === "" ? undefined : doi,
            url: url === "" ? undefined : url,
            title: title === "" ? undefined : title,
            route: args.route || "auto",
            outDir: outDir === "" ? undefined : outDir,
          },
          540_000,
          exec.signal,
        );
      },
    },
    {
      name: "scnu_browser_stop",
      description:
        "Close the persistent SCNU Chrome window and clear its stop file. Use it only when the user asks to shut the library browser down; the next library tool call starts a fresh window.",
      parameters: { type: "object", properties: {}, additionalProperties: false },
      output: { schema: paperOutput, render: renderJson },
      isConcurrencySafe: () => false,
      timeoutMs: 60_000,
      async execute(_args, exec) {
        return runAgent({ op: "stop" }, 45_000, exec.signal);
      },
    },
  ];

  for (const tool of tools) ctx.tools.register(tool);
  ctx.logger?.info?.(
    "[scnu-access] loaded: scnu_browser_open/state/login, scnu_library_fetch, scnu_browser_stop",
  );
}

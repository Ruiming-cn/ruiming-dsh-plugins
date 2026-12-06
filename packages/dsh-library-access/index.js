/**
 * dsh-library-access — host half.
 *
 * A general method for reaching full text through an institution's off-campus
 * routes; each institution is a JSON profile (see lib/profiles.py), SCNU ships
 * built in. Design notes:
 *  - ONE visible Chrome for the whole session. Tool calls never open or close a
 *    window; lib/host.py owns the profile and serves it over CDP, so the human
 *    keeps looking at the same window while they log in or clear a challenge.
 *  - Routes come from the profile: `federated` (CARSI / Shibboleth / OpenAthens,
 *    then the publisher's institutional login) and `proxy` (WebVPN / EZproxy
 *    rewrite the publisher URL).
 *  - The account is typed once in a terminal (lib/credentials.py) into the
 *    Windows Credential Manager; the Python agent fills allowed login pages
 *    with it. The password never passes through tool arguments or results.
 *  - A human handoff is reported as a status, never retried in a loop:
 *    `needs-login` / `login-failed` / `needs-human` tell the model to ask the
 *    user and then call again.
 */

import { spawn } from "node:child_process";
import { existsSync, readFileSync } from "node:fs";
import { homedir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
const AGENT = join(HERE, "lib", "agent.py");
const SKILL = join(HERE, "skill", "SKILL.md");
const DSH_HOME = (process.env.DSH_HOME || "").trim() || join(homedir(), ".dsh");

function pythonCommand() {
  const explicit = (process.env.LIBRARY_ACCESS_PYTHON || "").trim();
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
        LIBRARY_ACCESS_PORT: process.env.LIBRARY_ACCESS_PORT || "9333",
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
      finish(new Error(`library-access timed out after ${Math.round(timeoutMs / 1000)}s`));
    }, timeoutMs);

    const onAbort = () => {
      child.kill("SIGKILL");
      finish(new Error("library-access call cancelled"));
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
      finish(new Error(`could not start the library-access agent: ${error.message}`));
    });
    child.on("close", (code) => {
      const text = stdout.trim();
      if (text === "") {
        finish(
          new Error(
            `library-access produced no result (exit ${String(code)}): ${stderr.trim().slice(-600)}`,
          ),
        );
        return;
      }
      let parsed;
      try {
        parsed = JSON.parse(text);
      } catch (error) {
        finish(new Error(`library-access returned invalid JSON: ${String(error)}`));
        return;
      }
      finish(undefined, parsed);
    });

    child.stdin.end(JSON.stringify(request));
  });
}

/**
 * Read the methodology skill: one-line `name`/`description`/`whenToUse` front matter, then the body.
 * @param path - SKILL.md path.
 * @returns The runtime skill registration.
 */
export function readSkill(path) {
  const source = readFileSync(path, "utf8").replace(/\r\n/g, "\n");
  const match = /^---\n([\s\S]*?)\n---\n/.exec(source);
  if (match === null) throw new Error(`${path} has no front matter`);
  const fields = Object.fromEntries(
    match[1].split("\n").map((line) => {
      const separator = line.indexOf(":");
      return [line.slice(0, separator).trim(), line.slice(separator + 1).trim()];
    }),
  );
  return {
    name: fields.name,
    description: fields.description,
    ...(fields.whenToUse === undefined ? {} : { whenToUse: fields.whenToUse }),
    content: source.slice(match[0].length).trimStart(),
    source: "runtime",
    path,
  };
}

const institutionField = {
  type: "string",
  description:
    "Institution profile id (see library_setup). Optional when LIBRARY_ACCESS_INSTITUTION is set or only one profile is configured.",
};

const routeField = {
  type: "string",
  description:
    "Route id from the institution profile, e.g. `carsi` or `vpn` for SCNU (library_setup lists them).",
};

const resultOutput = {
  type: "object",
  properties: {
    ok: { type: "boolean" },
    status: { type: "string" },
    institution: { type: "string" },
    route: { type: "string" },
    paper: { type: "object", additionalProperties: true },
    file: { type: "object", additionalProperties: true },
    attempts: { type: "array", items: { type: "object", additionalProperties: true } },
    message: { type: "string" },
  },
  additionalProperties: true,
};

export const name = "dsh-library-access";
export const inject = ["tools"];

export function apply(ctx) {
  const tools = [
    {
      name: "library_setup",
      description:
        "Show what library access is configured: the institution profiles and their routes, which accounts are stored (username only, never a password), invalid profile files, the folder for new profiles, and the PowerShell command the USER runs in a terminal to store an account. Never ask the user for a password in chat; give them that command instead. Opens no browser.",
      parameters: { type: "object", properties: {}, additionalProperties: false },
      output: { schema: resultOutput, render: renderJson },
      isConcurrencySafe: () => true,
      timeoutMs: 60_000,
      async execute(_args, exec) {
        return runAgent({ op: "setup" }, 45_000, exec.signal);
      },
    },
    {
      name: "library_open",
      description:
        "Open a URL in the persistent visible library Chrome window and report what the page shows (title, snippet, whether it is a challenge or a paywall). The window is shared and stays open between calls; this never restarts it. Give a proxy route (e.g. route=vpn) to load the URL through that institution's proxy; `direct` (default) loads it as is.",
      parameters: {
        type: "object",
        properties: {
          url: { type: "string", description: "Absolute http(s) URL." },
          institution: institutionField,
          route: { ...routeField, description: `${routeField.description} \`direct\` (default) loads the URL unchanged.` },
          front: {
            type: "boolean",
            description: "Bring the window to the front (default true).",
          },
        },
        required: ["url"],
        additionalProperties: false,
      },
      output: { schema: resultOutput, render: renderJson },
      isConcurrencySafe: () => false,
      timeoutMs: 180_000,
      async execute(args, exec) {
        const url = String(args.url || "").trim();
        if (!/^https?:\/\//i.test(url)) throw new Error("url must start with http:// or https://");
        return runAgent(
          {
            op: "open",
            url,
            institution: args.institution,
            route: args.route || "direct",
            front: args.front !== false,
          },
          150_000,
          exec.signal,
        );
      },
    },
    {
      name: "library_state",
      description:
        "Read the current page of the persistent library Chrome window without navigating: url, title, and whether the page is a bot challenge or a paywall. Cheap enough to call before deciding what to do.",
      parameters: { type: "object", properties: {}, additionalProperties: false },
      output: { schema: resultOutput, render: renderJson },
      isConcurrencySafe: () => true,
      timeoutMs: 120_000,
      async execute(_args, exec) {
        return runAgent({ op: "state" }, 90_000, exec.signal);
      },
    },
    {
      name: "library_login",
      description:
        "Log the chosen route in. Fronts the library Chrome window on the route's login page; when an account is stored it is typed in automatically (only on the hosts the profile allows), and a captcha or second factor is left to the user in the window. Then waits for the login to finish. Returns loggedIn, the autofill outcome and a hint. If it times out the window stays open, so the user can finish and the next call picks it up.",
      parameters: {
        type: "object",
        properties: {
          institution: institutionField,
          route: { ...routeField, description: `${routeField.description} Defaults to the profile's first route.` },
          timeoutMinutes: {
            type: "integer",
            minimum: 1,
            maximum: 15,
            description: "How long to wait for the login to finish (default 6).",
          },
        },
        additionalProperties: false,
      },
      output: { schema: resultOutput, render: renderJson },
      isConcurrencySafe: () => false,
      timeoutMs: 1_080_000,
      async execute(args, exec) {
        const minutes = typeof args.timeoutMinutes === "number" ? args.timeoutMinutes : 6;
        return runAgent(
          { op: "login", institution: args.institution, route: args.route, timeoutMinutes: minutes },
          (minutes + 2) * 60_000,
          exec.signal,
        );
      },
    },
    {
      name: "library_fetch",
      description:
        "Get a paper as PDF and save it under the workspace references/ directory. Give a DOI (preferred), an article URL, or a title. A URL that is itself a PDF is saved directly; then open access (arXiv, OpenAlex, publisher citation_pdf_url) is tried; then the institution's routes in profile order (route=auto) or the one route given. A route logs in by itself with the stored account; a route that cannot be reached is recorded as `failed` and the next route still runs. A title must name exactly one paper: a title shorter than three words, one matched by several different papers, or one with no close match returns `not-found` with the candidates instead of downloading anything — ask the user which one, or use its DOI. Returns status downloaded / not-found / needs-login / login-failed / needs-human / paywalled / failed with the attempts it made; report a non-downloaded status to the user instead of calling again in a loop. One file per call; never batch.",
      parameters: {
        type: "object",
        properties: {
          doi: { type: "string", description: "DOI, with or without https://doi.org/." },
          url: { type: "string", description: "Article page URL." },
          title: { type: "string", description: "Paper title when no DOI/URL is known." },
          institution: institutionField,
          route: {
            ...routeField,
            description: `${routeField.description} \`auto\` (default) tries every route in profile order.`,
          },
          outDir: {
            type: "string",
            description: "Absolute output directory; default <cwd>/references.",
          },
        },
        additionalProperties: false,
      },
      output: { schema: resultOutput, render: renderJson },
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
            institution: args.institution,
            route: args.route || "auto",
            outDir: outDir === "" ? undefined : outDir,
          },
          540_000,
          exec.signal,
        );
      },
    },
    {
      name: "library_stop",
      description:
        "Close the persistent library Chrome window. Waits up to 15 s for the browser host to exit and reports `stopped`; the stop request is removed once the host is gone. Use it only when the user asks to shut the library browser down; the next library tool call starts a fresh window.",
      parameters: { type: "object", properties: {}, additionalProperties: false },
      output: { schema: resultOutput, render: renderJson },
      isConcurrencySafe: () => false,
      timeoutMs: 60_000,
      async execute(_args, exec) {
        return runAgent({ op: "stop" }, 45_000, exec.signal);
      },
    },
  ];

  for (const tool of tools) ctx.tools.register(tool);
  const skill = readSkill(SKILL);
  ctx.inject(["skills"], (skillsCtx) => {
    skillsCtx.effect(() => skillsCtx.skills.register(skill), "library-access: methodology skill");
  });
  ctx.logger?.info?.(
    "[library-access] loaded: library_setup/open/state/login/fetch/stop and the library-access skill",
  );
}

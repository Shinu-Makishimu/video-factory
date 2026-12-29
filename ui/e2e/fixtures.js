// Every worker gets a server of its own with an empty project folder.
import { test as base, expect } from "@playwright/test";
import { spawn, spawnSync } from "node:child_process";
import { cpSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";

export const repo = resolve(import.meta.dirname, "../..");
const windows = process.platform === "win32";
const program = join(repo, "ui/target/debug", windows ? "video-factory-ui.exe" : "video-factory-ui");
export const python = process.env.FACTORY_PYTHON ?? join(repo, ".venv", windows ? "Scripts/python.exe" : "bin/python");

export const test = base.extend({
  factory: [async ({}, use) => {
    const root = mkdtempSync(join(tmpdir(), "video-factory-"));
    mkdirSync(join(root, "private/directions"), { recursive: true });
    cpSync(join(repo, "examples/direction.json"), join(root, "examples/direction.json"));
    writeFileSync(join(root, "factory.local.json"), JSON.stringify({ runs: "runs" }));
    const ollama = createServer((_, answer) => answer.end(JSON.stringify({ models: [{ name: "small-writer" }] })));
    await new Promise((ready) => ollama.listen(0, "127.0.0.1", ready));
    const child = spawn(program, ["--root", root, "--port", "0", "--no-open"], {
      env: {
        ...process.env,
        FACTORY_PYTHON: python,
        FACTORY_STAND_IN: join(repo, "ui/e2e/stand_in.py"),
        FACTORY_OLLAMA: `127.0.0.1:${ollama.address().port}`,
        VIDEO_FACTORY_CONFIG: join(root, "factory.local.json"),
      },
    });
    const address = await new Promise((found, failed) => {
      let text = "";
      child.stdout.on("data", (part) => {
        text += part;
        const match = text.match(/http:\/\/\S+/);
        if (match) found(match[0]);
      });
      child.stderr.on("data", (part) => failed(new Error(String(part))));
      child.on("error", failed);
    });
    await use({
      address,
      root,
      read: (id) => JSON.parse(readFileSync(join(root, id), "utf8")),
      /** A direction of its own for one test, based on the example. */
      project(name, change = () => {}) {
        const doc = JSON.parse(readFileSync(join(repo, "examples/direction.json"), "utf8"));
        doc.title = name;
        change(doc);
        const id = `private/directions/${name}.json`;
        writeFileSync(join(root, id), JSON.stringify(doc, null, 2));
        return id;
      },
    });
    if (windows) spawnSync("taskkill", ["/PID", String(child.pid), "/T", "/F"]);
    else child.kill();
    ollama.close();
    rmSync(root, { recursive: true, force: true, maxRetries: 10, retryDelay: 200 });
  }, { scope: "worker" }],
  baseURL: async ({ factory }, use) => use(factory.address),
  // A mistake in the script of the page fails the test that met it.
  page: async ({ page }, use) => {
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    await use(page);
    expect(errors).toEqual([]);
  },
});

export { expect };

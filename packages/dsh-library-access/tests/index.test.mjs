import assert from "node:assert/strict";
import { fileURLToPath } from "node:url";
import { test } from "node:test";
import { apply, readSkill } from "../index.js";

const SKILL = fileURLToPath(new URL("../skill/SKILL.md", import.meta.url));

/** Apply the plugin against recording services; `skills` is present only when asked for. */
function mount({ skills }) {
  const tools = [];
  const registeredSkills = [];
  const ctx = {
    tools: { register: (tool) => tools.push(tool) },
    logger: { info() {} },
    inject(names, callback) {
      assert.deepEqual(names, ["skills"]);
      if (!skills) return;
      callback({
        effect: (fn) => fn(),
        skills: {
          register(skill) {
            registeredSkills.push(skill);
            return () => {};
          },
        },
      });
    },
  };
  apply(ctx);
  return { tools, registeredSkills };
}

test("registers the six library tools with closed parameter schemas", () => {
  const { tools } = mount({ skills: false });
  assert.deepEqual(
    tools.map((tool) => tool.name),
    ["library_setup", "library_open", "library_state", "library_login", "library_fetch", "library_stop"],
  );
  for (const tool of tools) {
    assert.equal(tool.parameters.type, "object", tool.name);
    assert.equal(tool.parameters.additionalProperties, false, tool.name);
    assert.equal(typeof tool.execute, "function", tool.name);
    assert.ok(tool.timeoutMs > 0, tool.name);
  }
  const byName = Object.fromEntries(tools.map((tool) => [tool.name, tool]));
  for (const name of ["library_open", "library_login", "library_fetch"]) {
    assert.ok(byName[name].parameters.properties.institution, `${name} takes an institution`);
    assert.equal(byName[name].parameters.properties.route.type, "string", `${name} route is a profile route id`);
  }
  assert.ok(!JSON.stringify(tools.map((tool) => tool.parameters)).toLowerCase().includes("password"));
});

test("the login tool outlives the longest wait it offers", () => {
  const { tools } = mount({ skills: false });
  const login = tools.find((tool) => tool.name === "library_login");
  assert.ok(login.timeoutMs >= (login.parameters.properties.timeoutMinutes.maximum + 2) * 60_000);
});

test("registers the methodology skill when the skills service exists", () => {
  const { registeredSkills } = mount({ skills: true });
  assert.equal(registeredSkills.length, 1);
  const [skill] = registeredSkills;
  assert.equal(skill.name, "library-access");
  assert.match(skill.name, /^[a-z0-9]+(?:-[a-z0-9]+)*$/);
  assert.ok(skill.description.length > 0);
  assert.ok(skill.whenToUse.length > 0);
  assert.equal(skill.source, "runtime");
  assert.equal(skill.path, SKILL);
  assert.ok(skill.content.startsWith("# 通过机构图书馆获取文献全文"));
  assert.ok(!skill.content.includes("whenToUse:"), "front matter is stripped");
});

test("works without the skills service", () => {
  const { tools, registeredSkills } = mount({ skills: false });
  assert.equal(tools.length, 6);
  assert.equal(registeredSkills.length, 0);
});

test("readSkill parses the front matter of the shipped skill", () => {
  const skill = readSkill(SKILL);
  assert.equal(skill.name, "library-access");
  assert.match(skill.content, /## 3\. 接入一所新机构/);
});

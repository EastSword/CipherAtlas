"use strict";
const show = (selector) => $(selector).showModal();
const closeDialog = (selector) => $(selector).close();
const formAction = (id, fn) =>
  ($(id).onsubmit = (e) => {
    e.preventDefault();
    busy(e.submitter, () => fn(values(e)));
  });
for (const modal of document.querySelectorAll("dialog"))
  modal.addEventListener("close", () => {
    for (const p of modal.querySelectorAll("input[type=password]"))
      p.value = "";
  });
async function start() {
  session = await api("session");
  if (!session.name) {
    const setup = session.setup;
    for (const id of ["#repeat", "#bootstrap", "#strength"])
      $(id).hidden = !setup;
    $("#setupFile").required = setup;
    field("#login", "again").required = setup;
    field("#login", "password").autocomplete = setup
      ? "new-password"
      : "current-password";
    $("#welcome").textContent = setup ? "创建本机管理员" : "登录密图";
    $("#enter").textContent = setup ? "初始化并登录" : "登录";
    $("#enter").disabled = false;
    drawKnot();
    return;
  }
  document.body.classList.toggle("viewer", session.role !== "admin");
  document.body.classList.remove("locked");
  $("#gate").hidden = true;
  $("header").hidden = $("main").hidden = false;
  $("#profile").replaceChildren(
    el("span", session.name.slice(0, 1).toUpperCase(), "avatar"),
    el("span", session.name),
    glyph("down"),
  );
  $("#identity").textContent =
    session.name + " · " + (session.role === "admin" ? "管理员" : "复核员");
  await route();
}
$("#login").onsubmit = async (e) => {
  e.preventDefault();
  const x = values(e);
  $("#enter").disabled = true;
  try {
    if (session.setup) {
      if (x.password !== x.again) throw Error("两次密码输入不一致");
      const file = $("#setupFile").files[0];
      if (!file || file.size > 128) throw Error("请选择 setup-code.txt");
      x.code = await file.text();
    }
    delete x.again;
    await api(session.setup ? "setup" : "login", x);
    $("#login").reset();
    location.reload();
  } catch (err) {
    $("#loginError").textContent = err.message;
    $("#enter").disabled = false;
  }
};
$("#profile").onclick = async () => {
  show("#accountDialog");
  if (session.role === "admin") await people();
};
$("#signout").onclick = async () => {
  await api("logout", {});
  location.reload();
};
formAction("#passwordForm", async (x) => {
  await api("password", x);
  location.reload();
});
formAction("#reviewerForm", async (x) => {
  await api("reviewer", x);
  $("#reviewerForm").reset();
  await people();
});
async function people() {
  const users = await api("users");
  $("#reviewers").replaceChildren(
    ...users
      .filter((u) => u.role === "review")
      .map((u) => {
        const line = el("div", u.name, "row");
        line.append(
          button(u.enabled ? "停用" : "启用", async (e) => {
            const input = field("#reviewerForm", "password");
            if (!input.value) {
              input.focus();
              return alert("请先在下方填写管理员当前密码");
            }
            await busy(e.currentTarget, async () => {
              await api("toggle", { name: u.name, password: input.value });
              input.value = "";
              await people();
            });
          }),
        );
        return line;
      }),
  );
}
$("#group").onchange = (e) => load(null, false, Number(e.target.value));
$("#summary").onclick = () => load(null);
let renaming;
function orgForm(rename) {
  renaming = rename ? orgId : null;
  $("#orgForm h2").textContent = rename ? "重命名组织" : "创建组织";
  field("#orgForm", "name").value = rename
    ? groups.find((g) => g.id === orgId).name
    : "";
  show("#orgDialog");
}
$("#createGroup").onclick = () => orgForm(false);
$("#renameGroup").onclick = () => orgForm(true);
formAction("#orgForm", async (x) => {
  if (renaming) x.id = renaming;
  const g = await api("org", x);
  closeDialog("#orgDialog");
  await load(null, false, g.id);
});
$("#manageProject").onclick = () => {
  $("#projectName").textContent = current.url;
  $("#purge").reset();
  $("#projectDialog details").open = false;
  $("#verifyTitle").textContent =
    "输入仓库名 " + current.url.split("/").pop() + " 确认删除";
  const choices = groupOptions().filter(([, id]) => id !== orgId && id !== 0);
  options(field("#transfer", "org"), choices);
  $("#transfer button:not([type])").disabled = !choices.length;
  $("#unassign").disabled = !orgId;
  show("#projectDialog");
};
async function move(to) {
  const g = await api("move", { url: current.url, from: orgId, to });
  closeDialog("#projectDialog");
  await load(current.id, false, g.id);
}
formAction("#transfer", (x) => move(Number(x.org)));
$("#unassign").onclick = (e) => busy(e.currentTarget, () => move(0));
formAction("#purge", async (x) => {
  const out = await api("delete", { ...x, url: current.url, from: orgId });
  closeDialog("#projectDialog");
  if (out.pending)
    alert("记录已删除，部分本地文件未能清理。服务重启时将重试。");
  await load(null);
});
let cursor = 0;
async function events() {
  const records = await api("audit/" + cursor);
  $("#moreEvents").hidden = records.length <= 100;
  for (const row of records.slice(0, 100)) {
    const tr = el("tr");
    for (const k of ["created", "actor", "action", "target", "result"])
      tr.append(el("td", row[k] || "—"));
    $("#events").append(tr);
    cursor = row.id;
  }
}
$("#logs").onclick = async () => {
  cursor = 0;
  $("#events").replaceChildren();
  show("#journal");
  await events();
};
$("#moreEvents").onclick = (e) => busy(e.currentTarget, events);
let rules,
  language = "python",
  library = "hashlib",
  lookupNo = 0,
  activeMethod;
const display = {
  cpp: "C / C++ · Objective-C",
  go: "Go",
  java: "Java",
  kotlin: "Kotlin",
  javascript: "JavaScript / TypeScript",
  swift: "Swift",
  python: "Python",
  rust: "Rust",
};
const keyFor = (m = "", s = "", l = library) => [language, l, m, s];
const matchChange = (key) =>
  rules.changes.find((r) => JSON.stringify(r.key) === JSON.stringify(key));
async function update(key, mode, alg = "") {
  const [lang, lib, module, symbol] = key;
  rules = await api("rule", {
    lang,
    lib,
    module,
    symbol,
    mode,
    alg,
    version: rules.version,
  });
  await drawRules();
}
function policyButton(selector, key, label) {
  const off = matchChange(key);
  $(selector).textContent = (off ? "恢复" : "排除") + label;
  $(selector).onclick = (e) =>
    busy(e.currentTarget, async () => {
      if (!off && !confirm("后续所有项目将排除 " + label + "，确认应用？"))
        return;
      await update(key, off ? "reset" : "exclude");
    });
}
async function drawRules() {
  const langs = Object.keys(rules.languages);
  $("#engine").textContent =
    "Cryptogrep 1.3.0 + CipherAtlas · 规则 v" +
    rules.version +
    " · " +
    langs.length +
    " 组语言规则。配置对所有组织的新扫描生效，既有结果保留。";
  $("#languageList").replaceChildren(
    ...langs.map((k) =>
      button(
        display[k] || k,
        () => {
          language = k;
          library = rules.languages[k].libs[0];
          $("#ruleSearch").value = "";
          drawRules();
        },
        language === k ? "" : "plain",
      ),
    ),
  );
  const data = rules.languages[language];
  $("#formats").textContent =
    "支持 " +
    Object.values(data.grammars)
      .flat()
      .map((x) => "." + x)
      .join("  ") +
    "　·　" +
    data.libs.length +
    " 个库目录";
  options(
    $("#library"),
    data.libs.map((l) => [l, l]),
  );
  $("#library").value = library;
  policyButton("#switchLang", keyFor("", "", ""), display[language]);
  policyButton("#switchLib", keyFor(), library);
  $("#changed summary").textContent =
    "本地规则 · " + rules.changes.length + " 项";
  $("#overrides").replaceChildren(
    ...rules.changes.map((r) => {
      const item = el(
        "div",
        r.key.filter(Boolean).join(" / ") + " → " + (r.alg || "排除"),
        "row",
      );
      if (session.role === "admin")
        item.append(
          button("恢复", (e) =>
            busy(e.currentTarget, () => update(r.key, "reset")),
          ),
        );
      return item;
    }),
  );
  await lookup();
}
async function lookup() {
  const epoch = ++lookupNo;
  const result = await api("lookup", {
    lang: language,
    lib: library,
    q: $("#ruleSearch").value,
  });
  if (epoch !== lookupNo) return;
  $("#matches").replaceChildren();
  for (const row of result.items) {
    const tr = el("tr"),
      info = el("td"),
      details = el("td"),
      actions = el("td");
    const key = keyFor(row.module, row.symbol),
      change = matchChange(key);
    const v = row.details || {},
      alg = v.algorithm;
    const source = alg?.argument
      ? "由第 " + alg.argument + " 个参数决定"
      : typeof alg === "string"
        ? alg
        : alg?.unknown || v.operation || "结合上下文判断";
    const title = { symbols: "精确", prefixes: "前缀", default: "模块默认" }[
      row.kind
    ];
    info.append(
      el("code", row.symbol),
      el("small", row.module + " · " + title),
    );
    const more = el("details");
    more.append(
      el("summary", "查看原始规则"),
      el("pre", JSON.stringify(v, null, 2)),
    );
    details.append(el("div", source));
    for (const [position, entries] of Object.entries(row.mapped)) {
      const examples = el("details");
      examples.append(
        el(
          "summary",
          "参数 " + position + " 的算法映射 · " + entries.length + " 条",
        ),
        el("pre", entries.map(([arg, alg]) => arg + " → " + alg).join("\n")),
      );
      details.append(examples);
    }
    details.append(more);
    if (matchChange(keyFor("", "", "")) || matchChange(keyFor()))
      actions.append(el("small", "上层已排除"));
    else if (change) actions.append(el("small", change.alg || "已排除"));
    if (row.kind === "symbols" && session.role === "admin")
      actions.append(
        button("配置", () => {
          activeMethod = key;
          $("#method").textContent = key.join(" / ");
          field("#override", "alg").value = change?.alg || "";
          field("#override", "mode").value =
            change && !change.alg ? "exclude" : "replace";
          field("#override", "mode").onchange();
          show("#configure");
        }),
      );
    tr.append(info, details, actions);
    $("#matches").append(tr);
  }
  $("#ruleNote").textContent = result.more
    ? "已显示前 80 条。请输入更具体的方法名缩小范围。"
    : result.items.length + " 条匹配规则";
}
$("#capabilities").onclick = (e) =>
  busy(e.currentTarget, async () => {
    rules = await api("rules");
    $("#ruleSearch").value = "";
    await drawRules();
    show("#rules");
  });
$("#library").onchange = (e) => {
  library = e.target.value;
  $("#ruleSearch").value = "";
  drawRules();
};
let timeout;
$("#ruleSearch").oninput = () => {
  clearTimeout(timeout);
  timeout = setTimeout(lookup, 200);
};
field("#override", "mode").onchange = () => {
  const replace = field("#override", "mode").value === "replace";
  $("#algoValue").hidden = !replace;
  field("#override", "alg").required = replace;
};
formAction("#override", async (x) => {
  await update(activeMethod, x.mode, x.alg);
  closeDialog("#configure");
});
window.addEventListener("unhandledrejection", (e) => {
  if (!document.hidden) alert(e.reason.message || "读取失败");
});
initAppearance();
start().catch((e) => {
  $(session?.name ? "#empty" : "#loginError").textContent = e.message;
});

// A projected trefoil formed from parallel strands. No external fonts or images.
function drawKnot() {
  const canvas = $("#knot"),
    ctx = canvas.getContext("2d");
  const { cos, sin, PI } = Math,
    turn = 2 * PI;
  ctx.clearRect(0, 0, canvas.width, canvas.height);
  const center = (t) => {
    const a = t * 2 + 0.32,
      r = 2.25 + 0.85 * cos(3 * t);
    const x = r * cos(a),
      y = r * sin(a),
      z = 1.18 * sin(3 * t);
    return [
      x * 0.94 + z * 0.34,
      y * 0.95 - z * 0.31,
      z * 0.86 - x * 0.34 + y * 0.31,
    ];
  };
  const curves = [];
  for (let i = 0; i <= 680; i++) {
    const t = (i / 680) * turn,
      [x, y, z] = center(t),
      [a, b, c] = center(t + 0.001);
    const u = Math.atan2(b - y, a - x),
      v = Math.atan2(c - z, Math.hypot(b - y, a - x));
    const ring = [];
    for (let j = 0; j < 68; j++) {
      const p = (j / 68) * turn + t * 2,
        sz = 0.64 + 0.1 * cos(3 * t),
        l = sz * cos(p),
        m = sz * sin(p);
      const X = x - l * sin(u) - m * cos(u) * sin(v),
        Y = y + l * cos(u) - m * sin(u) * sin(v),
        Z = z + m * cos(v);
      const zoom = 149 * (1 + 0.038 * Z);
      ring.push([682 + X * zoom, 620 + Y * zoom, Z, p]);
    }
    curves.push(ring);
  }
  const pieces = [];
  for (let i = 0; i < 680; i++)
    for (let j = 0; j < 68; j++) {
      const a = curves[i][j],
        b = curves[i + 1][j],
        k = (j + 1) % 68;
      pieces.push([a, b, curves[i + 1][k], curves[i][k], i, j]);
    }
  pieces.sort((a, b) => a[0][2] - b[0][2]);
  ctx.lineJoin = "round";
  for (const [a, b, c, d, i, j] of pieces) {
    const z = a[2],
      light = 0.5 + 0.5 * cos(a[3] - 1.3),
      h = 220 + 19 * cos(i * 0.017) + 7 * z;
    ctx.beginPath();
    ctx.moveTo(a[0], a[1]);
    ctx.lineTo(b[0], b[1]);
    ctx.lineTo(c[0], c[1]);
    ctx.lineTo(d[0], d[1]);
    ctx.closePath();
    ctx.fillStyle = "hsl(" + h + " 60% " + (12 + light * 7 + z * 2.6) + "%)";
    ctx.fill();
    ctx.beginPath();
    ctx.moveTo(a[0], a[1]);
    ctx.lineTo(b[0], b[1]);
    ctx.strokeStyle =
      "hsla(" +
      h +
      ",100%," +
      (46 + light * 25 + z * 6) +
      "%," +
      (0.42 + 0.31 * light) +
      ")";
    ctx.lineWidth = j % 6 === 0 ? 2.4 : 1.35;
    ctx.stroke();
    if (i % 7 === 0) {
      ctx.fillStyle = "rgba(188,220,255,.74)";
      ctx.fillRect(a[0] - 1.3, a[1] - 1.3, 2.6, 2.6);
    }
  }
}

"use strict";
const $ = (s) => document.querySelector(s),
  el = (name, text, cls) => {
    const n = document.createElement(name);
    if (text != null) n.textContent = text;
    if (cls) n.className = cls;
    return n;
  };
let runs = [],
  current,
  rows = [],
  page = 0,
  selected,
  loading = 0;
const isTest = (r) =>
  /(^|\/)(tests?|testdata|fixtures?|__tests__)(\/|$)|(^|\/)test_|(_test|\.test)\./i.test(
    r.path,
  );
async function api(path, body) {
  const response = await fetch(
    "/api/" + path,
    body
      ? {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        }
      : {},
  );
  const value = await response.json();
  if (response.status === 401) location.reload();
  if (!response.ok) throw Error(value.error || "读取失败");
  return value;
}
function options(node, values) {
  node.replaceChildren(
    ...values.map(([label, value]) => new Option(label, value)),
  );
}
function label(url) {
  return new URL(url).pathname.slice(1);
}
let orgId = 0,
  groups = [],
  session;
const groupOptions = () =>
  groups.map((g) => [g.name + "  (" + g.projects + ")", g.id]);
async function load(id, keep = false, requested = orgId) {
  const epoch = ++loading,
    [list, orgs] = await Promise.all([api("runs"), api("orgs")]);
  if (epoch !== loading) return;
  const run = list.find((r) => r.id === id);
  const gid =
    run?.org ?? (orgs.some((g) => g.id === requested) ? requested : 0);
  const data = await api(run ? "run/" + run.id : "org/" + gid);
  if (epoch !== loading) return;
  runs = list;
  groups = orgs;
  orgId = gid;
  options($("#group"), groupOptions());
  $("#group").value = gid;
  current = run || { id: null, org: gid, state: "完成", ...data };
  rows = run ? data : data.rows;
  window.history.replaceState(null, "", run ? "#run-" + id : "#org-" + gid);
  $("#empty").hidden = true;
  $("#view").hidden = false;
  $("#summary").classList.toggle("here", !run);
  for (const selector of [
    "#manageProject",
    "#timer",
    "#again",
    ".tabs",
    ".meta",
  ])
    $(selector).hidden = !run;
  $("#renameGroup").hidden = !!run || !gid;
  $("#groupNote").hidden = !!run;
  const projects = [
    ...new Set(runs.filter((r) => r.org === gid).map((r) => r.url)),
  ];
  $("#repoCount").textContent = "项目　" + projects.length;
  $("nav").replaceChildren();
  for (const url of projects) {
    const latest = runs.find((r) => r.url === url),
      btn = el("button", label(url), current.url === url ? "active" : "");
    btn.append(
      el(
        "small",
        new URL(url).host +
          " · " +
          (latest.state === "完成"
            ? latest.total + " 条原始记录"
            : latest.state),
      ),
    );
    btn.onclick = () => load(latest.id);
    $("nav").append(btn);
  }
  if (run) {
    $("#project").textContent = label(run.url);
    options(
      $("#version"),
      runs
        .filter((r) => r.url === run.url)
        .map((r) => [
          (r.sha || "等待提交").slice(0, 10) +
            " · " +
            (r.ref || "默认分支") +
            " · " +
            r.created +
            " UTC · " +
            r.origin,
          r.id,
        ]),
    );
    $("#version").value = run.id;
    $("#version").title = run.sha || "";
    $("#state").textContent =
      run.state +
      "　" +
      run.files +
      " 个源文件 · 跳过 " +
      run.skipped +
      " · 规则 v" +
      run.policy;
  } else {
    diffRequest++;
    $("#diff").hidden = true;
    $("#inventory").hidden = false;
    $("#overview").classList.add("chosen");
    $("#changes").classList.remove("chosen");
    $("#project").textContent = data.group.name + " · 组织总览";
    const ok = data.versions.filter((v) => v.run).length;
    const note = $("#groupNote");
    note.replaceChildren(
      el(
        "p",
        projects.length
          ? "已汇总 " +
              ok +
              " / " +
              projects.length +
              " 个项目 · 每个仓库仅取最近一次成功扫描，跨分支和标签去重。"
          : "当前组织还没有项目。可批量导入仓库，或在其他组织的「管理项目」里转移项目。",
        "hint",
      ),
    );
    for (const v of data.versions.filter((v) => v.run !== v.latest)) {
      const r = list.find((r) => r.id === v.latest);
      if (r)
        note.append(
          el(
            "small",
            label(r.url) +
              " · " +
              r.state +
              (v.run ? "，沿用 #" + v.run : "，未计入"),
          ),
        );
    }
  }
  if (!keep) {
    $("#q").value = "";
    $("#scope").selectedIndex = 0;
    $("#status").selectedIndex = 0;
    page = 0;
  }
  const old = $("#alg").value;
  const algs = [...new Set(rows.map((r) => r.effective))].sort();
  options($("#alg"), [["全部算法", ""], ...algs.map((a) => [a, a])]);
  if (keep && algs.includes(old)) $("#alg").value = old;
  render();
  if (run) updateDiff(keep);
}
function render() {
  const scope = $("#scope").selectedIndex,
    status = $("#status"),
    q = $("#q").value.toLowerCase();
  const scoped = rows.filter((r) => !scope || isTest(r) === (scope === 2));
  const valid = scoped.filter((r) => r.status !== "误报"),
    dist = new Map();
  for (const r of valid)
    dist.set(r.effective, (dist.get(r.effective) || 0) + 1);
  const metrics = [
    ["命中记录", valid.length],
    ["算法 / 模式", dist.size - Number(dist.has("未知"))],
    ["算法未知", dist.get("未知") || 0],
    ["待复核", valid.filter((r) => r.status === "待复核").length],
  ];
  if (!current.url)
    metrics.splice(1, 0, ["涉及项目", new Set(valid.map((r) => r.url)).size]);
  $("#metrics").classList.toggle("five", !current.url);
  $("#metrics").replaceChildren(
    ...metrics.map(([name, num]) => {
      const d = el("div");
      d.append(el("small", name), el("b", num));
      return d;
    }),
  );
  $("#charts").replaceChildren();
  for (const [name, n] of [...dist].sort((a, b) => b[1] - a[1])) {
    const btn = el("button", name),
      bar = el("progress");
    bar.max = valid.length;
    bar.value = n;
    btn.append(el("span", n), bar);
    btn.onclick = () => {
      $("#alg").value = $("#alg").value === name ? "" : name;
      page = 0;
      render();
    };
    $("#charts").append(btn);
  }
  if (!valid.length)
    $("#charts").textContent =
      current.state === "完成"
        ? "所选路径未发现已收录的调用，仍需核实覆盖范围。"
        : current.state;
  const filtered = scoped.filter(
    (r) =>
      (!status.selectedIndex || r.status === status.value) &&
      (!$("#alg").value || r.effective === $("#alg").value) &&
      [r.url, r.path, r.symbol, r.lib, r.effective, r.note]
        .join(" ")
        .toLowerCase()
        .includes(q),
  );
  const pages = Math.max(1, Math.ceil(filtered.length / 25));
  page = Math.max(0, Math.min(page, pages - 1));
  $("#count").textContent =
    filtered.length + " 条记录 · 第 " + (page + 1) + " / " + pages + " 页";
  $("#prev").disabled = !page;
  $("#next").disabled = page + 1 >= pages;
  $("#inventory tbody").replaceChildren();
  for (const r of filtered.slice(page * 25, page * 25 + 25)) {
    const tr = el("tr"),
      a = el("td", r.effective),
      s = el("td"),
      p = el("td"),
      e = el("td");
    if (r.engine_alg && r.engine_alg !== r.alg)
      a.append(el("small", "引擎 " + r.engine_alg));
    if (r.effective !== r.alg) a.append(el("small", "原判 " + r.alg));
    s.append(el("code", r.symbol), el("small", r.lib + " · " + r.op));
    const link = el("a", r.path + ":" + r.line + ":" + r.col);
    const repo = r.url || current.url;
    if (r.url)
      p.append(
        button(
          label(r.url) + " · " + r.sha.slice(0, 8),
          () => load(r.run),
          "jump",
        ),
      );
    link.href =
      repo +
      (new URL(repo).host === "github.com" ? "/blob/" : "/-/blob/") +
      (r.sha || current.sha) +
      "/" +
      r.path.split("/").map(encodeURIComponent).join("/") +
      "#L" +
      r.line;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    p.append(link);
    if (isTest(r)) p.append(el("small", "测试路径"));
    const b = el(
      "button",
      r.status,
      r.status === "待复核" ? "tag pending" : "tag",
    );
    b.onclick = () => review(r);
    b.title = r.note || "人工复核";
    e.append(b);
    tr.append(a, s, p, e);
    $("#inventory tbody").append(tr);
  }
}
async function review(r) {
  const history = await api("history/" + r.id);
  selected = r;
  const source = await api("source/" + r.id).catch(() => []);
  $("#source").replaceChildren(
    ...source.map(([n, s]) =>
      el("div", n + "  " + s, n === r.line ? "focus" : ""),
    ),
  );
  $("#original").textContent =
    (r.url ? label(r.url) + " · " : "") +
    r.path +
    ":" +
    r.line +
    " · " +
    r.symbol +
    " · 原始判断 " +
    r.alg;
  const f = $("#edit").elements;
  f.alg.value = r.effective;
  f.status.value = r.rev ? r.status : "已确认";
  f.note.value = "";
  $("#history").replaceChildren(
    ...history.map((x) =>
      el("p", x.created + " UTC · " + x.status + " · " + x.alg + "　" + x.note),
    ),
  );
  $("#review").showModal();
}
$("#edit").onsubmit = async (e) => {
  e.preventDefault();
  try {
    await api("edit", {
      id: selected.id,
      rev: selected.rev,
      ...Object.fromEntries(new FormData(e.target)),
    });
    $("#review").close();
    await load(current.id, true);
  } catch (err) {
    alert(err.message);
  }
};
for (const b of document.querySelectorAll(".cancel"))
  b.onclick = () => b.closest("dialog").close();
for (const s of ["#q", "#alg", "#scope", "#status"])
  $(s).oninput = () => {
    page = 0;
    render();
  };
$("#version").onchange = (e) => load(Number(e.target.value));
$("#prev").onclick = () => {
  page--;
  render();
};
$("#next").onclick = () => {
  page++;
  render();
};
$("#download").onclick = async () => {
  await api("export", {
    kind: current.url ? "run" : "org",
    ids: [current.id ?? orgId],
  });
  const a = el("a");
  a.href = URL.createObjectURL(
    new Blob(
      [
        JSON.stringify(
          current.url
            ? { run: current, findings: rows }
            : {
                organization: current.group,
                versions: current.versions,
                findings: rows,
              },
          null,
          2,
        ),
      ],
      {
        type: "application/json",
      },
    ),
  );
  a.download =
    "CipherAtlas-inventory-" +
    (current.sha || current.id || "org-" + orgId) +
    ".json";
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 5000);
};

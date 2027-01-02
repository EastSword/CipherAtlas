"use strict";
const onboarding = (() => {
  const admin = () => session.role === "admin";
  const active = () => admin() && session.guide?.state === "active";
  const names = [
    "创建组织",
    "接入项目",
    "完成扫描",
    "查看结果",
    "认识常用功能",
  ];
  const manual = $("#manual"),
    band = $("#guideBand"),
    quests = $("#quests");
  const symbol = (name) => glyph(name);
  let saving = false,
    chapter = 0,
    touring = false,
    guideRun,
    topics = [];
  const action = (title, fn, cls = "") =>
    button(title, (e) => busy(e.currentTarget, fn), cls);
  const groupName = (id) => groups.find((g) => g.id === id)?.name;
  function progress() {
    const group = orgId || groups.find((g) => g.id > 0)?.id;
    const list = runs.filter((r) => r.org === group);
    const finished = list.filter((r) => r.state === "完成");
    const viewed = runs.find(
      (r) => r.org && r.id === session.guide?.viewed && r.state === "完成",
    );
    const target =
      viewed ||
      finished.find((r) => r.id === current.id) ||
      finished[0] ||
      list.find(pending) ||
      list[0];
    const step = viewed
      ? 4
      : finished.length
        ? 3
        : list.length
          ? 2
          : group
            ? 1
            : 0;
    return { group, target, step };
  }
  async function save(op, extra = {}) {
    saving = true;
    try {
      session.guide = await api("guide", { op, ...extra });
      draw();
    } finally {
      saving = false;
    }
  }
  function sync(next) {
    if (
      !current ||
      saving ||
      !next ||
      JSON.stringify(next) === JSON.stringify(session.guide)
    )
      return;
    session.guide = next;
    draw();
  }
  async function jump(index) {
    const { group, target, step } = progress();
    if (index > step) return;
    if (index === 0) {
      if (group) return load(null, false, group);
      return orgForm(false);
    }
    if (index === 1) {
      if (orgId !== group) await load(null, false, group);
      return openImport();
    }
    if (index === 2) {
      if (pending(target) || target.state === "完成") return load(target.id);
      if (target.org !== orgId) await load(target.id);
      return openImport(target);
    }
    if (!target) return;
    if (current.id !== target.id) await load(target.id);
    if (!$("#diff").hidden) tab(false);
    if (index === 3) {
      if (step === 3) await save("view", { run: target.id });
      $("#metrics").scrollIntoView({ block: "center" });
      return;
    }
    openBook(true, target);
  }
  $("#questToggle").prepend(symbol("flag"));
  $("#questToggle").append(symbol("down"));
  $("#questToggle").onclick = (e) => {
    const steps = $("#questSteps");
    steps.hidden = !steps.hidden;
    e.currentTarget.setAttribute("aria-expanded", String(!steps.hidden));
  };
  $("#tryRepo").onclick = () => {
    const input = field("#new", "urls");
    if (
      (input.value.trim() ||
        picked.size ||
        field("#new", "token").value ||
        field("#new", "account").value) &&
      !confirm("改用公开示例？将清空本次已选仓库、地址和临时令牌。")
    )
      return;
    field("#new", "account").value = "";
    field("#new", "token").value = "";
    field("#new", "minutes").value = "0";
    pick();
    input.value = "https://github.com/pallets/werkzeug 3.1.9";
    input.focus();
  };
  function scanStage(blocked, empty) {
    const stage = $("#runStage");
    $("#inventory").classList.toggle("withoutResults", !!blocked || empty);
    stage.hidden = !blocked;
    if (!blocked) return;
    const stages = ["排队中", "下载中", "扫描中", "完成"];
    const activeStep = stages.indexOf(current.state);
    const heading = el(
      "h3",
      activeStep < 0 ? "本次没有生成清单" : "正在准备密码资产清单",
    );
    const trace = el("div", null, "runLine");
    if (activeStep >= 0) {
      for (const [i, name] of [
        "排队",
        "下载源码",
        "识别密码调用",
        "生成清单",
      ].entries()) {
        const item = el(
          "div",
          null,
          i < activeStep ? "passed" : i === activeStep ? "live" : "",
        );
        item.append(
          symbol(i < activeStep ? "ok" : ["clock", "repo", "scan", "audit"][i]),
          el("span", name),
        );
        trace.append(item);
      }
    }
    const previous = runs.find(
      (r) => r.url === current.url && r.state === "完成",
    );
    stage.replaceChildren(heading, trace);
    if (previous)
      stage.append(
        action(
          "查看上次成功结果 · " + previous.sha.slice(0, 10),
          () => load(previous.id),
          "plain",
        ),
      );
    else
      stage.append(
        el(
          "p",
          activeStep < 0
            ? "未生成的清单不计入组织总览。请在上方检查原因。"
            : "可以离开这个页面，保持本机服务运行即可。",
          "hint",
        ),
      );
  }
  function draw() {
    if (!current) return;
    const { step, group, target } = progress();
    const on = active();
    quests.hidden = !on;
    const empty = !current.url && !current.versions?.length;
    const blocked = current.url && current.state !== "完成";
    scanStage(blocked, empty);
    const intro = empty && on && step <= 1;
    const show = on || empty || blocked;
    band.hidden = !show;
    $("#view").hidden = intro;
    if (!show) return;
    if (on) {
      $("#questCount").textContent = step + " / 5";
      $("#questProgress").value = step;
      $("#questSteps").replaceChildren(
        ...names.map((name, i) => {
          const b = action("", () => jump(i), "quest");
          b.append(
            i < step ? symbol("ok") : el("span", i + 1),
            el("span", name),
          );
          if (i === step) b.setAttribute("aria-current", "step");
          if (i < step) b.classList.add("passed");
          b.disabled = i > step;
          return b;
        }),
      );
    }
    band.className = intro ? "intro" : "";
    let label = on ? "入门任务　" + (step + 1) + " / 5" : "工作台",
      title,
      desc,
      cta,
      fn,
      secondary;
    if (on) {
      const retry = step === 2 && !pending(target);
      [title, desc, cta] = [
        [
          "先为项目创建一个组织",
          "把同一团队维护的仓库放在一起，之后就能跨项目查看算法分布和待复核的调用。可以用部门或业务线命名。",
          "创建组织",
        ],
        [
          "接入第一个代码仓库",
          "将仓库导入「" +
            groupName(group) +
            "」。支持 GitHub 和 GitLab，也可以用公开示例试跑，无需令牌。提交后自动开始扫描。",
          "接入项目",
        ],
        [
          retry
            ? "这次扫描没有可用结果"
            : target?.state + " · " + (target ? labelFor(target) : ""),
          retry
            ? failure(target)
            : "进度会自动更新。扫描成功后即可查看结果，离开页面不会中断任务。",
          retry ? "重新导入" : "查看进度",
        ],
        [
          "扫描完成，查看第一份清单",
          target
            ? labelFor(target) +
              " · " +
              target.files +
              " 个源文件 · " +
              target.total +
              " 条原始记录。" +
              (target.total
                ? "点击统计卡片可以筛选明细。"
                : "零命中只代表当前规则没有匹配。")
            : "",
          "查看结果",
        ],
        [
          "最后一步，了解常用功能",
          "从一条记录找到调用它的接口，再看看如何安排复核、对比版本和跟踪迁移。",
          session.guide?.chapter ? "继续导览" : "开始导览",
        ],
      ][step];
      fn = () => jump(step);
      if (step === 1)
        secondary = action("管理托管连接", () => manage(), "plain");
      if (step === 2 && !retry) fn = () => showPlans();
    }
    if (blocked && (!on || current.id !== target?.id || step !== 2)) {
      label = "扫描状态";
      title = current.state;
      desc = pending(current)
        ? "结果将在扫描成功后自动更新。"
        : failure(current);
      cta = pending(current) ? "查看进度" : "重新导入";
      fn = () => (pending(current) ? showPlans() : openImport(current));
      if (!admin()) cta = "";
    } else if (!on && empty) {
      title = "这个组织还没有项目";
      desc = admin()
        ? "导入 GitHub 或 GitLab 仓库，首次扫描完成后会显示资产统计。"
        : "请联系管理员导入仓库，或切换到已有项目的组织。";
      cta = admin() ? "导入仓库" : "功能说明";
      fn = () => (admin() ? openImport() : openBook(false));
    }
    const body = el("div", null, "startText"),
      buttons = el("div", null, "startActions");
    body.append(el("small", label), el("h2", title), el("p", desc));
    if (cta) buttons.append(action(cta, fn, "startCTA"));
    if (secondary) buttons.append(secondary);
    if (on) buttons.append(action("稍后再说", () => save("pause"), "quiet"));
    band.replaceChildren(body, buttons);
    if (intro) {
      const preview = el("div", null, "startPreview");
      preview.append(el("small", "示例 · 订单服务"));
      for (const [ico, title, caption] of [
        ["repo", "payments / api", "代码仓库"],
        ["link", "POST /orders/sign", "业务接口"],
        ["key", "RSA · SHA-256", "密码算法"],
      ]) {
        const node = el("div");
        node.append(symbol(ico), el("b", title), el("small", caption));
        preview.append(node);
      }
      band.append(preview);
      const foot = el("div", null, "startFoot");
      for (const [icon, name, copy] of [
        ["scan", "定位调用", "追到文件与行号"],
        ["layers", "查看血缘", "了解接口与算法的关系"],
        ["flag", "跟进迁移", "记录责任人和验收依据"],
      ]) {
        const item = el("div");
        item.append(symbol(icon), el("b", name), el("small", copy));
        foot.append(item);
      }
      band.append(foot);
    }
  }
  const labelFor = (r) => label(r.url);
  function failure(r) {
    if (r.state === "无支持的源文件")
      return "检查分支、语言和排除规则。没有可分析的文件，无法判断项目是否使用了密码算法。";
    return (
      labelFor(r) +
      " · " +
      r.state +
      "。请核对连接与分支后重试，失败的扫描不计入统计。"
    );
  }
  // One catalogue powers the first-run tour and the searchable manual.
  const pages = [
    [
      "grid",
      "组织与项目",
      "怎样按团队盘点？",
      "用左侧的组织空间切换团队。组织总览只汇总每个项目最近一次成功扫描，同一仓库的分支和历史版本放在一起。",
      "点击项目进入版本清单。管理员可以通过「管理项目」转移或移出项目。",
      "组织用于分组，同一实例的账号可查看所有组织。",
      "查看组织总览",
      "#summary",
    ],
    [
      "link",
      "仓库与扫描",
      "如何接入 GitHub 和 GitLab？",
      "公开仓库直接填写地址。私有仓库先到「托管连接」保存只读凭据，再从「批量导入」选择仓库和组织。",
      "每行一个仓库地址，后面可空一格写分支或标签。提交后自动扫描，进度在「扫描计划」查看。",
      "在「托管平台」选择「自建 GitLab」后可添加站点。HTTP 明文传输令牌与源码，优先选择 HTTPS。",
      "批量导入",
      "#add",
    ],
    [
      "scan",
      "资产清单",
      "从统计数字找到源码",
      "点击命中记录、算法未知或待复核卡片查看明细。环形图和右侧排行也可以筛选。",
      "在源码复核区搜索文件、函数或路由，选择「仅业务源码」排除常见测试和依赖目录。点状态查看调用代码。",
      "一条命中对应一个代码位置。算法未知表示规则还不能确定算法。",
      "定位统计卡片",
      "#metrics",
    ],
    [
      "flag",
      "优先处理与复核",
      "先看哪些记录？",
      "「优先处理」按业务路径整理策略命中、未知算法和其他待复核项。点击一条记录，查看判定依据、原始算法和源码。",
      "自动确认只表示算法识别证据充分。可以修正判断、标记误报，或由管理员创建迁移任务。",
      "策略使用原始引擎结果。算法判断准确也可能需要迁移。",
      "打开优先处理",
      "#prioritize",
    ],
    [
      "layers",
      "算法血缘",
      "哪个接口在使用这个算法？",
      "在「算法血缘」切换算法、函数、HTTP 接口和算法组合等视角。展开分支，查看函数、密码 API 和具体行号。",
      "点调用位置核对参数来源。如果某个路由未显示，可按函数或 API 查找。",
      "静态可达的调用不一定在某次请求中执行。同一函数出现多种算法也不代表它们有数据依赖。",
      "打开算法血缘",
      "#treeOpen",
    ],
    [
      "clock",
      "定时扫描与版本对比",
      "怎样发现新增的调用？",
      "「版本对比」查看两次源码扫描。「制品证据」导入 CycloneDX 1.7 与构建声明，核对文件、Cargo features 和运行观测。",
      "按文件或算法筛选新增、减少的调用。需要核实时回到目标提交，再查看具体代码位置。",
      "差异按同类调用数量计算。只改变行号不会计为新增。",
      "查看版本对比",
      "#changes",
    ],
    [
      "key",
      "运行与迁移",
      "旧密钥还有谁在用？",
      "打开「运行与迁移」，导入脱敏观测，给服务绑定仓库。按环境和密钥版本反查使用它的调用链。",
      "在「证书与密钥」查看到期或退役情况。管理员可以从源码或资产创建任务，验收时填写验证依据。",
      "运行信息需要另行导入。台账不会主动探测内网或修改外部密钥。",
      "打开运行与迁移",
      "#govOpen",
    ],
    [
      "edit",
      "能力与规则",
      "如何解释一次识别？",
      "选择语言和库，搜索方法名，展开原始规则或参数映射，核对算法由哪个参数决定。",
      "管理员可排除指定规则或修正精确方法的算法。新规则用于所有组织之后提交的扫描。",
      "旧版本保留原规则结果。修改后重新扫描可查看效果。",
      "浏览能力与规则",
      "#capabilities",
    ],
    [
      "export",
      "导出与审计",
      "如何交付盘点结果？",
      "项目成功扫描后可导出 CBOM 密码资产清单、SARIF 分析报告，以及带复核说明的 JSON。",
      "导出前检查路径、仓库名和备注。管理员可以在「审计日志」查找扫描、复核和导出记录。",
      "CBOM 和 SARIF 基于引擎结果。人工修订请查看 JSON。",
      "定位导出区域",
      "#reviewTitle",
    ],
  ];
  function openBook(tour, r) {
    touring = tour;
    guideRun = r;
    topics = pages.filter((p) => admin() || p[7] !== "#add");
    chapter = tour ? Math.min(session.guide.chapter, topics.length - 1) : 0;
    $("#bookSearch").value = "";
    $("#bookSearch").hidden = tour;
    $("#guideResume").hidden = tour || !admin();
    $("#guideResume").textContent =
      active() || session.guide?.state === "paused"
        ? "继续入门任务"
        : "开启入门任务";
    $("#manualTitle").textContent = tour ? "功能导览" : "功能说明";
    book();
    manual.showModal();
    $("#bookIndex [aria-current=true]")?.scrollIntoView({
      block: "nearest",
      inline: "nearest",
    });
  }
  $("#handbook").onclick = () => openBook(false);
  $("#guideResume").onclick = (e) =>
    busy(e.currentTarget, async () => {
      if (!active()) await save("start");
      manual.close();
      $("#questSteps").hidden = false;
      $("#questToggle").setAttribute("aria-expanded", "true");
      if (progress().step === 4) await jump(4);
      else band.scrollIntoView({ block: "center" });
    });
  function matches() {
    const q = $("#bookSearch").value.trim().toLowerCase();
    return topics
      .map((p, i) => (p.join(" ").toLowerCase().includes(q) ? i : -1))
      .filter((i) => i >= 0);
  }
  $("#bookSearch").oninput = () => {
    chapter = matches()[0] ?? -1;
    book();
  };
  async function turn(i) {
    if (touring) await save("chapter", { chapter: i, run: guideRun.id });
    chapter = i;
    book();
  }
  function book() {
    const list = matches(),
      idx = list.indexOf(chapter);
    const index = $("#bookIndex"),
      page = $("#bookPage");
    index.replaceChildren();
    for (const i of list) {
      const [icon, name] = topics[i];
      const b = action(name, () => turn(i), "quiet");
      b.prepend(symbol(icon));
      b.setAttribute("aria-current", String(i === chapter));
      b.disabled = touring && i > chapter + 1;
      index.append(b);
    }
    page.replaceChildren();
    $("#bookFooter").hidden = !list.length;
    if (!list.length) {
      page.append(
        el("p", "没有匹配的说明，请尝试「扫描」「密钥」或「导出」。"),
      );
      return;
    }
    const [icon, name, title, one, two, hint, link, dest] = topics[chapter];
    const tag = el("div", name, "lessonTag");
    tag.prepend(symbol(icon));
    page.append(
      tag,
      el("h3", title),
      el("p", one),
      el("p", two),
      el("div", hint, "lessonTip"),
    );
    const node = $(dest);
    if (node?.getClientRects().length && !node.disabled) {
      page.append(
        action(
          link + " ↗",
          () => {
            manual.close();
            if (node.tagName === "BUTTON") node.click();
            else {
              node.scrollIntoView({ block: "center" });
              if (!matchMedia("(prefers-reduced-motion: reduce)").matches)
                node.animate(
                  [
                    { outline: "2px solid var(--blue)" },
                    { outline: "2px solid transparent" },
                  ],
                  { duration: 1700 },
                );
            }
          },
          "quiet",
        ),
      );
    }
    $("#bookCount").textContent = idx + 1 + " / " + list.length;
    $("#bookBack").disabled = idx === 0;
    const last = idx === list.length - 1;
    $("#bookNext").textContent = last
      ? touring
        ? "完成入门"
        : "关闭说明"
      : "下一步";
    $("#bookNext").onclick = (e) =>
      busy(e.currentTarget, async () => {
        if (!last) return turn(list[idx + 1]);
        if (touring) {
          await save("finish", { run: guideRun.id });
          manual.close();
          celebrate();
        } else manual.close();
      });
    $("#bookBack").onclick = (e) =>
      busy(e.currentTarget, () => turn(list[idx - 1]));
    page.scrollTop = 0;
    if (manual.open)
      index
        .querySelector("[aria-current=true]")
        ?.scrollIntoView({ block: "nearest", inline: "nearest" });
  }
  function celebrate() {
    $("#medal").replaceChildren(symbol("ok"));
    $("#congrats").textContent =
      labelFor(guideRun) +
      " 已扫描 " +
      guideRun.files +
      " 个源文件，得到 " +
      guideRun.total +
      " 条原始记录。";
    $("#graduation").showModal();
    if (matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    $("#medal").animate(
      [
        { transform: "scale(.3)" },
        { transform: "scale(1.12)" },
        { transform: "scale(1)" },
      ],
      { duration: 480 },
    );
    for (let i = 0; i < 52; i++) {
      const piece = el("i");
      $("#ribbons").append(piece);
      const x = (Math.random() - 0.5) * 540;
      const flight = piece.animate(
        [
          { transform: "translateY(0) rotate(0deg)" },
          {
            transform:
              "translate(" +
              x * 0.75 +
              "px,-" +
              (40 + Math.random() * 105) +
              "px) rotate(195deg)",
            offset: 0.35,
            opacity: 1,
          },
          {
            transform: "translate(" + x + "px,240px) rotate(520deg)",
            opacity: 0,
          },
        ],
        {
          duration: 1050 + Math.random() * 850,
          delay: Math.random() * 180,
          fill: "both",
        },
      );
      flight.onfinish = () => piece.remove();
    }
  }
  return { draw, sync };
})();

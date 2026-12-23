// Open a direct client of an existing TUI terminal only on a user click.
import { View, div } from "gpui-kit";
import { h_flex, v_flex } from "gpui-base";
import { checking, focused, hc, home, layout, panes, props, readTextFile, run, terminals, theme } from "herdr";
import { readdir } from "fs/promises";

const states = {
  blocked: ["▲", "待确认", "blocked"],
  failed: ["×", "失败", "ansi1"],
  working: ["●", "运行中", "working"],
  done: ["✓", "已完成", "done"],
  idle: ["○", "空闲", "muted"],
};
const rank = Object.keys(states);
const tools = { codex: "Codex", claude: "Claude", pi: "Pi", agy: "Agy" };

function attached(id) {
  return terminals().find(t => t.state === "live" && !t.address.includes("/") &&
    t.labels?.["argus.tui"] === id && t.argv?.[t.argv.length - 1] === id);
}

export default class Argus extends View {
  init(_props, cx) {
    this.panel = null;
    this.message = "等待 Argus";
    this.activeOnly = false;
    this.folder = home() + "/.local/state/herdr/plugins/local.argus/app";
    this.server = props()?.server;
    if (checking()) return;
    this.refresh(cx);
    cx.timer.every(1000, cx => this.refresh(cx));
  }

  refresh(cx) {
    if (this.reading) return;
    this.reading = true;
    cx.spawn(async cx => {
      let message = "";
      try {
        let file;
        if (/^[a-f0-9]{12}$/.test(this.server)) {
          file = "panel-" + this.server + ".json";
        } else {
          const list = (await readdir(this.folder)).filter(f => /^panel-[a-f0-9]{12}\.json$/.test(f));
          if (list.length !== 1) throw new Error("No unique panel");
          file = list[0];
        }
        const data = JSON.parse(await readTextFile(this.folder + "/" + file));
        if (!Number.isFinite(data.at) || !Array.isArray(data.rows)) throw new Error("Invalid panel");
        this.panel = data;
        if (Date.now() - data.at * 1000 > 15000) message = "同步暂停";
        else if (data.errors?.length) message = "部分异常";
      } catch {
        message = this.panel ? "读取中断" : "等待 Argus";
      } finally {
        this.reading = false;
      }
      if (this.message !== message || this.stamp !== this.panel?.at) {
        this.message = message;
        this.stamp = this.panel?.at;
        cx.notify();
      }
    });
  }

  open(row, cx) {
    if (this.opening) return;
    const id = row.terminal;
    this.error = "";
    this.opening = id;
    cx.notify();
    cx.spawn(async cx => {
      try {
        if (this.message === "读取中断" || Date.now() - this.panel.at * 1000 > 15000)
          throw new Error("快照已过期，等待 Argus 恢复后重试");
        if (!/^term_[a-zA-Z0-9_-]+$/.test(id) || !this.panel.rows.some(r => r.terminal === id))
          throw new Error("原终端已变更，请刷新后重试");
        const socket = this.panel.socket;
        const base = home() + "/.config/herdr/";
        if (!socket?.startsWith(base) || !/^(sessions\/[\w-]+\/)?herdr\.sock$/.test(socket.slice(base.length)))
          throw new Error("未识别本机 TUI 地址");
        const live = attached(id);
        if (live && panes().some(p => p.terminal === live.address)) {
          run("pane.focus", { terminal: live.address });
          return;
        }
        let address = live?.address;
        if (!address) {
          const result = await hc(["run", "--bg", "--no-parent", "--rm", "--json",
            "--label", "argus.tui=" + id, "--", "/usr/bin/env", "HERDR_SOCKET_PATH=" + socket,
            home() + "/.local/bin/herdr", "terminal", "attach", id]);
          if (result.code !== 0) throw new Error("无法启动本机 Herdr 连接");
          address = JSON.parse(result.stdout).address;
          for (let i = 0; i < 20 && !attached(id); i++) await cx.sleep(50);
          if (attached(id)?.address !== address) throw new Error("连接失败，请检查原终端是否已关闭或被占用");
        }
        run("terminal.keep", { terminal: address, place: "tab" });
        for (let i = 0; i < 30; i++) {
          await cx.sleep(60);
          const pane = panes().find(p => p.terminal === address);
          if (!pane) continue;
          if (!live) run("tab.rename", { id: pane.tab, name: row.title.slice(0, 48) });
          return;
        }
        throw new Error("未打开标签页，请检查终端是否已被占用");
      } catch (error) {
        this.error = error.message || "连接失败，请重试";
      } finally {
        this.opening = null;
        cx.notify();
      }
    });
  }

  render() {
    const t = theme();
    const narrow = (layout()?.children?.find(n => n.id === "sidebar")?.size?.px ?? 268) < 160;
    const rows = this.panel?.rows ?? [];
    const active = rows.filter(r => r.state !== "idle");
    const list = this.activeOnly ? active : rows;
    const time = this.panel ? new Date(this.panel.at * 1000) : null;
    const stamp = time ? [time.getHours(), time.getMinutes(), time.getSeconds()].map(n => String(n).padStart(2, "0")).join(":") : "";
    const info = "点击打开原终端 · Ctrl+B 再按 Q 断开" + (stamp ? "\n上次同步 " + stamp : "") +
      (this.panel?.errors?.length ? "\n采集异常 " + this.panel.errors.join(", ") : "");
    const label = this.activeOnly ? "活跃 " + active.length : "全部 " + rows.length;
    const header = h_flex().flex_none().items_center().h(32).px(narrow ? 4 : 14).gap(6)
      .child(div().id("argus-live").tooltip(info).text_size(11)
        .text_color(this.message ? t.blocked : t.done).child(this.message ? "▲" : "●"))
      .child(div().flex_1().min_w(0).truncate().font_semibold().text_size(12).text_color(t.muted)
        .child(narrow ? "TUI" : "Argus · TUI"))
      .when(!narrow && !!this.message, el => el.child(div().text_size(11).text_color(t.blocked).child(this.message)))
      .when(!narrow, el => el.child(div().id("argus-filter").cursor_pointer().rounded(5).px(6).py(2)
        .text_size(11).text_color(this.activeOnly ? t.accent : t.muted).hover(s => s.bg(t.hover))
        .tooltip(this.activeOnly ? "显示全部会话" : "隐藏空闲会话")
        .on_click((_e, cx) => { this.activeOnly = !this.activeOnly; cx.notify(); }).child(label)));

    const current = terminals().find(t => t.address === focused()?.terminal)?.labels?.["argus.tui"];
    const items = [...list].sort((a, b) => rank.indexOf(a.state) - rank.indexOf(b.state)).map((r, i) => {
      const [symbol, state, color] = states[r.state] ?? ["?", "未知", "dim"];
      const tool = tools[r.tool] ?? r.tool;
      const question = r.question || (r.state === "blocked" ? "点击查看待确认提示" : "");
      const hint = r.placeholder ? "后台占位页 · 显示卡片时按 Enter 打开" : "点击打开原终端";
      const details = [tool + " · " + r.project + " · " + state, r.title, question, hint].filter(Boolean).join("\n");
      const ink = this.message && this.message !== "部分异常" ? t.dim : t[color];
      return v_flex().id("argus-row-" + (r.terminal || i)).flex_none().px(narrow ? 2 : 7).py(5).rounded(6)
        .when(!!current && current === r.terminal, el => el.bg(t.selected))
        .cursor_pointer().on_click((_e, cx) => this.open(r, cx))
        .hover(s => s.bg(t.hover)).tooltip(details)
        .child(h_flex().items_center().gap(6)
          .child(div().flex_none().w(13).text_size(12).text_color(ink).child(symbol))
          .when(!narrow, el => el.child(div().flex_1().min_w(0).truncate().text_color(r.inactive ? t.dim : t.foreground).child(r.title)))
          .child(div().flex_none().text_size(11).text_color(r.state === "idle" ? t.dim : ink)
            .child(this.opening && this.opening === r.terminal ? "连接中…" : narrow ? tool.slice(0, 2) : state)))
        .when(!narrow && r.placeholder && current === r.terminal, el =>
          el.child(div().ml(19).mt(3).text_size(12).text_color(t.accent).child(hint)))
        .when(!narrow && !!question, el => el.child(div().ml(19).mt(3).text_size(12).line_height("17px")
          .text_color(ink).child(question)));
    });
    return v_flex().size_full().min_h(0).text_size(13).child(header)
      .when(!!this.error, el => el.child(div().px(14).py(4).text_size(12).text_color(t.blocked).child(this.error)))
      .when(!items.length && !narrow, el => el.child(div().px(15).text_color(t.dim).text_size(12)
        .child(this.panel ? (this.activeOnly ? "没有活跃会话" : "旧 TUI 暂无会话") : "等待本机 Argus 快照")))
      .child(v_flex().id("argus-list").flex_1().min_h(0).px(narrow ? 0 : 7)
        .overflow_y_scrollbar().mode("hover").children(items));
  }
}

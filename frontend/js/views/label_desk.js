const ViewLabelDesk = {
  props: ["canWrite"],
  data() {
    return {
      trays: [],
      labels: [],
      locks: [],
      stacks: [],
      err: "",
      msg: "",
      tr: { tray_code: "", stack_id: null, grains_capacity: 500, lane: "月台A线" },
      lanes: [
        { key: "甲路", color: "#1f6b5c" },
        { key: "乙路", color: "#8a5a2d" },
      ],
      draft: {
        甲路: { label_code: "", tray_id: null, order_code: "", customer: "精品酒窖C001", grains_out: 200, lane: "甲路" },
        乙路: { label_code: "", tray_id: null, order_code: "", customer: "精品酒窖C002", grains_out: 200, lane: "乙路" },
      },
    };
  },
  async mounted() {
    await this.load();
  },
  methods: {
    async load() {
      try {
        const [t, l, k, s] = await Promise.all([
          CorkApi.trays(),
          CorkApi.labelDrafts(),
          CorkApi.locks(),
          CorkApi.stacks(),
        ]);
        this.trays = t.items || [];
        this.labels = l.items || [];
        this.locks = k.items || [];
        this.stacks = s.items || [];
        for (const lane of this.lanes) {
          if (this.draft[lane.key].tray_id == null && this.trays.length) {
            this.draft[lane.key].tray_id = this.trays[0].id;
          }
        }
        if (this.tr.stack_id == null && this.stacks.length) this.tr.stack_id = this.stacks[0].id;
        this.err = "";
      } catch (e) {
        this.err = e.message;
      }
    },
    trayOf(id) {
      return this.trays.find((t) => t.id === id);
    },
    async registerTray() {
      if (!this.canWrite) return;
      try {
        await CorkApi.trayRegister(this.tr);
        this.msg = `托盘 ${this.tr.tray_code} 已登记待贴标`;
        this.tr.tray_code = "";
        await this.load();
      } catch (e) {
        this.err = e.message;
      }
    },
    async openDraft(lane) {
      if (!this.canWrite) return;
      try {
        const body = { ...this.draft[lane] };
        await CorkApi.labelDraft(body);
        this.msg = `${lane}贴标草案已开：${body.label_code}`;
        this.draft[lane].label_code = "";
        this.draft[lane].order_code = "";
        await this.load();
      } catch (e) {
        this.err = e.message;
      }
    },
    async formalize(id) {
      if (!this.canWrite) return;
      try {
        const r = await CorkApi.labelFormal(id);
        this.msg = `贴标升正成功，正式出库单已写：${r.item.order_code}`;
        await this.load();
      } catch (e) {
        this.err = e.message;
        await this.load();
      }
    },
    badgeClass(status) {
      if (status === "正式") return "badge ok";
      if (status === "作废") return "badge dead";
      return "badge";
    },
  },
  template: `
  <div>
    <div class="panel">
      <h2>出库月台 · 托盘贴标互斥</h2>
      <p style="font-size:.85rem;color:#5a6b60;margin-bottom:.6rem">
        两路拣货可同开草案；升正时按「托盘贴标互斥」裁定——仅胜方写一次正式出库并扣库位，
        败方草案作废留痕，整单失败、正式出库不增。同托盘不可双胜。
      </p>
      <div class="form-row"><label>托盘号</label><input v-model="tr.tray_code" :disabled="!canWrite" placeholder="TR-...." /></div>
      <div class="form-row"><label>绑定垛 id</label><input type="number" v-model.number="tr.stack_id" :disabled="!canWrite" /></div>
      <div class="form-row"><label>承载粒数</label><input type="number" v-model.number="tr.grains_capacity" :disabled="!canWrite" /></div>
      <div class="form-row"><label>月台线</label><input v-model="tr.lane" :disabled="!canWrite" /></div>
      <button class="btn" :disabled="!canWrite" @click="registerTray">登记托盘</button>
    </div>

    <div class="cols-2">
      <div class="panel" v-for="lane in lanes" :key="lane.key">
        <h2 :style="{ color: lane.color }">{{ lane.key }} · 拣货贴标</h2>
        <div class="form-row"><label>贴标单号</label><input v-model="draft[lane.key].label_code" :disabled="!canWrite" placeholder="LB-...." /></div>
        <div class="form-row"><label>托盘 id</label><input type="number" v-model.number="draft[lane.key].tray_id" :disabled="!canWrite" /></div>
        <div class="form-row"><label>出库单号</label><input v-model="draft[lane.key].order_code" :disabled="!canWrite" placeholder="SH-...." /></div>
        <div class="form-row"><label>客户</label><input v-model="draft[lane.key].customer" :disabled="!canWrite" /></div>
        <div class="form-row"><label>贴标粒数</label><input type="number" v-model.number="draft[lane.key].grains_out" :disabled="!canWrite" /></div>
        <button class="btn ghost" :disabled="!canWrite" @click="openDraft(lane.key)">开贴标草案</button>
      </div>
    </div>

    <div class="panel">
      <h2>托盘台账</h2>
      <table class="data">
        <thead><tr><th>id</th><th>托盘号</th><th>绑定垛</th><th>货位</th><th>承载</th><th>垛余粒</th><th>状态</th><th>占有贴标</th></tr></thead>
        <tbody>
          <tr v-for="t in trays" :key="t.id">
            <td>{{t.id}}</td><td>{{t.tray_code}}</td><td>{{t.stack_code}}</td><td>{{t.bay_code}}</td>
            <td>{{t.grains_capacity}}</td><td>{{t.grain_remain}}</td>
            <td><span :class="t.status === '已贴出' ? 'badge ok' : 'badge'">{{t.status}}</span></td>
            <td>{{t.label_id || '—'}}</td>
          </tr>
        </tbody>
      </table>
    </div>

    <div class="panel">
      <h2>贴标单台账（草案 / 正式 / 作废留痕）</h2>
      <table class="data">
        <thead><tr><th>id</th><th>贴标号</th><th>托盘</th><th>拣货路</th><th>出库单</th><th>粒数</th><th>状态</th><th>胜</th><th>出库单id</th><th></th></tr></thead>
        <tbody>
          <tr v-for="l in labels" :key="l.id">
            <td>{{l.id}}</td><td>{{l.label_code}}</td><td>{{l.tray_id}}</td><td>{{l.lane}}</td>
            <td>{{l.order_code}}</td><td>{{l.grains_out}}</td>
            <td><span :class="badgeClass(l.status)">{{l.status}}</span></td>
            <td>{{l.win ? '胜' : '—'}}</td><td>{{l.ship_order_id || '—'}}</td>
            <td>
              <button v-if="l.status === '草稿'" class="btn" :disabled="!canWrite" @click="formalize(l.id)">升正贴标</button>
            </td>
          </tr>
        </tbody>
      </table>
    </div>

    <div class="panel">
      <h2>锁争用 · 托盘贴标互斥</h2>
      <table class="data">
        <thead><tr><th>锁键</th><th>持有人</th><th>凭据</th><th>起时</th></tr></thead>
        <tbody>
          <tr v-for="k in locks" :key="k.lock_key">
            <td>{{k.lock_key}}</td><td>{{k.holder}}</td><td>{{k.note}}</td><td>{{k.since}}</td>
          </tr>
          <tr v-if="!locks.length"><td colspan="4" style="color:#7a8a80">当前无持锁</td></tr>
        </tbody>
      </table>
    </div>

    <p v-if="msg" style="color:#1f6b5c">{{msg}}</p>
    <p v-if="err" class="err">{{err}}</p>
  </div>
  `,
};

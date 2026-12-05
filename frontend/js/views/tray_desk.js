const ViewTrayDesk = {
  props: ["canWrite", "dash"],
  data() {
    return {
      trays: [],
      labels: [],
      locks: [],
      err: "",
    };
  },
  async mounted() {
    await this.load();
  },
  methods: {
    async load() {
      try {
        const [t, l, k] = await Promise.all([
          CorkApi.trays(),
          CorkApi.labelDrafts(),
          CorkApi.locks(),
        ]);
        this.trays = t.items || [];
        this.labels = l.items || [];
        this.locks = k.items || [];
        this.err = "";
      } catch (e) {
        this.err = e.message;
      }
    },
    lockOf(trayId) {
      const key = `tray_label:${trayId}`;
      return this.locks.find((x) => x.lock_key === key);
    },
    labelsOf(trayId) {
      return this.labels.filter((x) => x.tray_id === trayId);
    },
  },
  template: `
  <div>
    <div class="panel">
      <h2>托盘占有总览</h2>
      <div class="cols-2" v-if="dash">
        <div class="stat"><span>托盘总数</span><strong>{{dash.trays_total || 0}}</strong></div>
        <div class="stat"><span>已贴出占有</span><strong>{{dash.trays_labeled || 0}}</strong></div>
      </div>
      <p style="font-size:.85rem;color:#5a6b60;margin:.6rem 0">
        每个托盘至多被一张正式贴标单占有；互斥锁键 <code>tray_label:&lt;托盘id&gt;</code>。
      </p>
      <table class="data">
        <thead><tr><th>id</th><th>托盘号</th><th>垛/货位</th><th>状态</th><th>贴标草案</th><th>正式/作废</th><th>互斥锁</th></tr></thead>
        <tbody>
          <tr v-for="t in trays" :key="t.id">
            <td>{{t.id}}</td>
            <td>{{t.tray_code}}<br /><span style="font-size:.75rem;color:#7a8a80">{{t.lane}}</span></td>
            <td>{{t.stack_code}}<br /><span style="font-size:.75rem;color:#7a8a80">{{t.bay_code}}</span></td>
            <td><span :class="t.status === '已贴出' ? 'badge ok' : 'badge'">{{t.status}}</span></td>
            <td>
              <span v-for="l in labelsOf(t.id).filter(x => x.status === '草稿')" :key="l.id" class="badge" style="margin-right:.25rem">
                {{l.label_code}}·{{l.lane}}
              </span>
              <span v-if="!labelsOf(t.id).some(x => x.status === '草稿')">—</span>
            </td>
            <td>
              <span v-for="l in labelsOf(t.id).filter(x => x.status !== '草稿')" :key="l.id"
                :class="l.status === '正式' ? 'badge ok' : 'badge dead'" style="margin-right:.25rem">
                {{l.label_code}}·{{l.status}}
              </span>
              <span v-if="!labelsOf(t.id).some(x => x.status !== '草稿')">—</span>
            </td>
            <td>
              <span v-if="lockOf(t.id)" class="badge dead">{{lockOf(t.id).note || lockOf(t.id).holder}}</span>
              <span v-else style="color:#7a8a80">空闲</span>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <p v-if="err" class="err">{{err}}</p>
  </div>
  `,
};

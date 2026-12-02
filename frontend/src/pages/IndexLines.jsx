import React, { useEffect, useState } from "react";
import { api } from "../api";

export default function IndexLines() {
  const [rows, setRows] = useState([]);
  const [err, setErr] = useState("");
  useEffect(() => {
    api("/索引").then(setRows).catch((e) => setErr(e.message));
  }, []);
  return (
    <section className="sheet">
      <h2>索引</h2>
      <p className="hint">
        「索引机位」是索引自己的说法，「段机位」是文件归属。改挂跟着卡走时两列同一笔改到新机位；
        两列不一致即为半截，改挂整笔回退。
      </p>
      {err && <p className="err">{err}</p>}
      <table>
        <thead>
          <tr><th>索引机位</th><th>段机位</th><th>卡</th><th>片段序号</th><th>槽</th><th>文件状态</th><th>索引</th><th>时间</th></tr>
        </thead>
        <tbody>
          {rows.map((r) => {
            const mismatch = r.index_camera_id !== r.segment_camera_id;
            return (
              <tr key={r.id} className={mismatch ? "row-bad" : ""}>
                <td>{r.index_camera_name}</td>
                <td>{r.segment_camera_name}</td>
                <td className="mono">{r.card_label || "—"}</td>
                <td className="mono">{r.seq}</td>
                <td className="mono">{r.slot_no}</td>
                <td><span className={`tag tag-${r.seg_state}`}>{r.seg_state}</span></td>
                <td><span className={`tag tag-${r.state}`}>{r.state}</span></td>
                <td className="mono">{r.at}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </section>
  );
}

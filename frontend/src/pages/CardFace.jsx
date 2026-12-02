import React, { useEffect, useState } from "react";
import { api } from "../api";

export default function CardFace() {
  const [rows, setRows] = useState([]);
  const [moves, setMoves] = useState([]);
  const [err, setErr] = useState("");
  const [msg, setMsg] = useState("");
  const [busy, setBusy] = useState(false);

  const load = () =>
    Promise.all([api("/卡面"), api("/改挂账本")])
      .then(([cards, ledger]) => {
        setRows(cards);
        setMoves(ledger || []);
      })
      .catch((e) => setErr(e.message));

  useEffect(() => {
    load();
  }, []);

  const move = async (row, toCameraId) => {
    setErr("");
    setMsg("");
    if (!toCameraId) return;
    setBusy(true);
    try {
      const out = await api(`/卡面/${row.id}/改挂`, {
        method: "POST",
        body: JSON.stringify({ to_camera_id: Number(toCameraId) }),
      });
      setMsg(
        `「${row.label}」从「${out.from_camera.name}」改到「${out.to_camera.name}」：` +
          `跟着卡走 ${out.moved_sealed} 段已封口，索引仍是已提交；两台圆盘已刷新。`
      );
      await load();
    } catch (e) {
      setErr(e.message);
    } finally {
      setBusy(false);
    }
  };

  const targets = (row) =>
    [...new Set(rows.map((r) => r.camera_name))].filter((name) => name !== row.camera_name);

  return (
    <section className="sheet">
      <h2>卡面</h2>
      <p className="hint">
        整张卡改到另一台机位名下时，卡上已有的段跟着卡走：段的机位、索引的机位说法一起改；
        原机位圆盘对应位置空出来，新机位圆盘把它们画出来。卡上有写入中的段时拒绝改挂。
      </p>
      {err && <p className="err">{err}</p>}
      {msg && <p className="ok">{msg}</p>}
      <table>
        <thead>
          <tr>
            <th>卡</th><th>机位</th><th>槽数</th><th>已封口</th><th>在写</th><th>空洞</th>
            <th>录制</th><th>改挂</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.id}>
              <td>{r.label}</td>
              <td className="mono">{r.camera_name}</td>
              <td className="mono">{r.slot_count}</td>
              <td className="mono">{r.sealed}</td>
              <td className="mono">{r.writing}</td>
              <td className="mono">{r.holes}</td>
              <td><span className={`tag tag-${r.rec_state}`}>{r.rec_state}</span></td>
              <td className="row-actions">
                <select
                  defaultValue=""
                  disabled={busy || r.writing > 0}
                  onChange={(e) => {
                    const v = e.target.value;
                    e.target.value = "";
                    if (v) move(r, v);
                  }}
                >
                  <option value="">{r.writing > 0 ? "写入中，不能改挂" : "改挂到…"}</option>
                  {targets(r).map((name) => (
                    <option key={name} value={name}>{name}</option>
                  ))}
                </select>
              </td>
            </tr>
          ))}
        </tbody>
      </table>

      <h3>改挂账本</h3>
      {moves.length === 0 && <p className="hint">还没有改挂。</p>}
      {moves.length > 0 && (
        <table>
          <thead>
            <tr><th>卡</th><th>从</th><th>到</th><th>归属</th><th>带走的封口</th><th>时间</th></tr>
          </thead>
          <tbody>
            {moves.map((m) => (
              <tr key={m.id}>
                <td>{m.card_label || `#${m.card_id}`}</td>
                <td className="mono">{m.from_camera_id}</td>
                <td className="mono">{m.to_camera_id}</td>
                <td>{m.verdict}</td>
                <td className="mono">{m.moved_sealed}</td>
                <td className="mono">{m.at}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  );
}

"""在常驻服务中解析已保存的回复，模型调用不占用数据库写锁或 QQ 执行器。"""
import json
import logging
import threading
import time
import tomllib

from . import db, incidents, llm, workbench
from .settings import ROOT

_threads = []
_lock = threading.Lock()
_logger = logging.getLogger(__name__)
RETRY_DELAYS = (5, 20)
LEASE_SECONDS = 90


def recover_pending():
    """仅在常驻服务启动时补齐待解析记录。不重跑已完成的报价或未归属消息。"""
    with db.connect() as c:
        c.execute("BEGIN IMMEDIATE")
        rows = c.execute(
            "SELECT s.id FROM supplier s WHERE s.sent_at IS NOT NULL AND s.status='parse_pending' "
            "AND EXISTS(SELECT 1 FROM message m WHERE m.supplier_id=s.id AND m.direction='in')"
        ).fetchall()
        for row in rows:
            workbench._enqueue_analysis(c, row["id"], retry_failed=True)
        # 旧版用未来的 next_at 兼作处理中标志。上次进程的未完成任务无需再等三分钟。
        c.execute("UPDATE analysis_job SET status='queued',next_at=0,attempts=0,error=NULL,suggestions=NULL "
                  "WHERE status='processing' OR (status='queued' AND next_at>0)")


def _current(c, sid, digest, lease):
    """同一供应商换了消息，或任务已由其他线程接管时，旧结果和旧错误均不能落库。"""
    if not c.execute("SELECT 1 FROM analysis_job WHERE supplier_id=? AND digest=? "
                     "AND status='processing' AND next_at=?", (sid, digest, lease)).fetchone():
        return False
    replies = workbench._incoming(c, sid)
    if not replies:
        c.execute("DELETE FROM analysis_job WHERE supplier_id=?", (sid,))
        return False
    if workbench._digest(replies) != digest:
        workbench._enqueue_analysis(c, sid)
        return False
    return True


def process_one():
    with db.connect() as c:
        c.execute("BEGIN IMMEDIATE")
        now = time.time()
        row = c.execute("SELECT * FROM analysis_job WHERE status IN ('queued','processing') AND next_at<=? "
                        "ORDER BY next_at,supplier_id LIMIT 1", (now,)).fetchone()
        if row is None:
            return False
        sid, digest, lease = row["supplier_id"], row["digest"], now + LEASE_SECONDS
        c.execute("UPDATE analysis_job SET status='processing',next_at=?,suggestions=NULL WHERE supplier_id=?",
                  (lease, sid))
    try:
        record = workbench.conversation(sid)
        replies = db.messages(sid, "in")
        if not replies or workbench._digest(replies) != digest:
            with db.connect() as c:
                c.execute("BEGIN IMMEDIATE")
                _current(c, sid, digest, lease)
            return True
        outgoing = db.messages(sid, "out")
        cfg = tomllib.loads((ROOT / "settings.toml").read_text(encoding="utf-8-sig"))
        q = dict(llm.parse_reply(record["part_no"], record["qty"], outgoing[0] if outgoing else "", replies,
                                 model=cfg.get("llm", {}).get("model")))
        suggestions = q.pop("reply_suggestions", [])
        with db.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            if not _current(c, sid, digest, lease):
                return True
            # 历史会话可能已有有效报价但还没有建议。补建议不能改变原报价和状态。
            parsed = c.execute(
                "SELECT 1 FROM supplier s JOIN quote q ON q.supplier_id=s.id WHERE s.id=? "
                "AND s.status!='parse_pending' AND (s.parsed_reply_hash=? OR (s.parsed_reply_hash IS NULL AND q.valid=1))",
                (sid, digest)).fetchone()
            if not parsed:
                valid = q["status"] == "quoted" and q["unit_price"] is not None
                c.execute("INSERT INTO quote(supplier_id,data_json,valid,updated_at) VALUES(?,?,?,?) "
                          "ON CONFLICT(supplier_id) DO UPDATE SET data_json=excluded.data_json,valid=excluded.valid,updated_at=excluded.updated_at",
                          (sid, json.dumps(q, ensure_ascii=False), int(valid), time.time()))
                status = {"quoted": "quoted", "no_stock": "no_stock", "asking": "asking"}.get(q["status"], "sent")
                c.execute("UPDATE supplier SET status=?,parsed_reply_hash=? WHERE id=? "
                          "AND status NOT IN ('sending','identity_unverified','send_uncertain')", (status, digest, sid))
            c.execute("UPDATE analysis_job SET status='done',suggestions=?,error=NULL,next_at=0 WHERE supplier_id=?",
                      (json.dumps(suggestions, ensure_ascii=False), sid))
    except Exception as e:
        kind = llm.error_kind(e)
        attempt = row["attempts"] + 1
        retry = kind not in llm.PERMANENT and attempt <= len(RETRY_DELAYS)
        with db.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            if not _current(c, sid, digest, lease):
                return True
            c.execute("UPDATE analysis_job SET attempts=?,status=?,next_at=?,error=? WHERE supplier_id=?",
                      (attempt, "queued" if retry else "failed",
                       time.time() + RETRY_DELAYS[attempt-1] if retry else 0, kind, sid))
        incidents.record_parse_failure("analysis", e, supplier_id=sid)
    return True


def _loop():
    while True:
        try:
            if process_one():
                continue
        except Exception as exc:
            _logger.warning("后台报价队列暂时不可用（%s）", type(exc).__name__)
        time.sleep(2)


def start():
    with _lock:
        _threads[:] = [t for t in _threads if t.is_alive()]
        if not _threads:
            recover_pending()
        # 同一回复只有一个处理者，单个供应商的超时不阻塞另一家。
        while len(_threads) < 2:
            thread = threading.Thread(target=_loop, daemon=True, name="reply-analysis")
            thread.start()
            _threads.append(thread)

# 用旧版真实表结构验证升级、冲突、事务与重启，不触发网络和推送。
import sqlite3
import tempfile
import unittest
from pathlib import Path

from astrbot_plugin_openai_status.data import db, history_store, subscription_store


class SessionMigrationTest(unittest.TestCase):
    """旧版已有 subscriptions 和 push_records，但没有迁移版本号。"""

    def setUp(self):
        """直接建旧表，不能先走新版初始化，否则已经标记迁移完成。"""
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "openai_status.db"
        self.conn = db.connect(self.path)
        self.conn.executescript(db._SCHEMA)

    def tearDown(self):
        """关闭文件句柄后删除临时库。"""
        self.conn.close()
        self.temp.cleanup()

    def add(self, address: str, note: str = "", enabled: bool = True):
        """向旧表写入指定会话。"""
        ok, reason = subscription_store.create(self.conn, address, note, enabled)
        self.assertTrue(ok, reason)

    def test_migrate_once_and_keep_unrelated_sessions(self):
        """跨实例、裸群号、非群会话和升级后新增的群互不干扰。"""
        self.add("12345", "原备注", False)
        self.add("worker:old:GroupMessage:99999")
        untouched = ["qq:GroupMessage:openid_xyz", "bot:FriendMessage:12345", "bot:OtherMessage:456"]
        for address in untouched:
            self.add(address)
        old = subscription_store.list_subscriptions(self.conn)[0]
        db.init_db(self.conn)
        first, second, *rest = subscription_store.list_subscriptions(self.conn)
        self.assertEqual(first.session, "snowluma:GroupMessage:12345")
        self.assertEqual((first.id, first.note, first.enabled), (old.id, "原备注", False))
        self.assertEqual((first.created_at, first.updated_at), (old.created_at, old.updated_at))
        self.assertEqual(second.session, "snowluma:GroupMessage:99999")
        self.assertEqual([row.session for row in rest], untouched)
        self.add("napcat:GroupMessage:12345")
        subscription_store.delete(self.conn, second.id)
        before = subscription_store.list_subscriptions(self.conn)
        self.conn.close()
        self.conn = db.connect(self.path)
        db.init_db(self.conn)
        self.assertEqual(subscription_store.list_subscriptions(self.conn), before)

    def test_conflicts_preserve_existing_or_newest_and_archive_others(self):
        """已有目标的停用状态优先；其他冲突按更新时间选取并保留原行。"""
        target = "snowluma:GroupMessage:1"
        self.add(target, "已停用", False)
        self.add("napcat:GroupMessage:1", "旧备注")
        self.add("aiocqhttp:GroupMessage:2", "最近更新")
        self.add("other:GroupMessage:2", "旧值")
        self.conn.execute("UPDATE subscriptions SET updated_at='2020-01-01' WHERE id=4")
        self.conn.commit()
        for session in (target, "123", "napcat:GroupMessage:1"):
            history_store.record_push(self.conn, session, "key", "changes", session, True, "")
        db.init_db(self.conn)
        first, second = subscription_store.list_subscriptions(self.conn)
        self.assertEqual((first.session, first.note, first.enabled), (target, "已停用", False))
        self.assertEqual((second.session, second.note), ("snowluma:GroupMessage:2", "最近更新"))
        archived = self.conn.execute("SELECT note FROM subscriptions_legacy_conflicts")
        self.assertEqual({row[0] for row in archived}, {"旧备注", "旧值"})
        pushes = self.conn.execute("SELECT session, message FROM push_records ORDER BY id")
        self.assertEqual([tuple(row) for row in pushes], [(target, target), ("snowluma:GroupMessage:123", "123")])
        backup = self.conn.execute("SELECT session FROM push_records_legacy_conflicts").fetchone()
        self.assertEqual(backup[0], "napcat:GroupMessage:1")
        self.conn.execute("UPDATE push_records_legacy_conflicts SET created_at='2000-01-01'")
        self.assertEqual(history_store.purge_expired(self.conn, 30), 1)

    def test_onebot_member_group_prefix_is_only_removed_on_upgrade(self):
        """旧版群成员会话按群归并，升级后相同输入按原始完整 ID 保存。"""
        address = "napcat:GroupMessage:111_222"
        self.add(address)
        db.init_db(self.conn)
        self.add(address)
        db.init_db(self.conn)
        rows = subscription_store.list_subscriptions(self.conn)
        self.assertEqual([row.session for row in rows], ["snowluma:GroupMessage:222", address])

    def test_failure_rolls_back_both_tables_and_version(self):
        """第二张表失败时第一张表也回滚，再次启动可以重试。"""
        address = "napcat:GroupMessage:12345"
        self.add(address)
        history_store.record_push(self.conn, address, "key", "changes", "正文", True, "")
        self.conn.execute(
            "CREATE TRIGGER fail BEFORE UPDATE ON push_records BEGIN SELECT RAISE(ABORT, 'stop'); END"
        )
        with self.assertRaises(sqlite3.IntegrityError):
            db.init_db(self.conn)
        self.assertEqual(self.conn.execute("PRAGMA user_version").fetchone()[0], 0)
        self.assertEqual(subscription_store.list_subscriptions(self.conn)[0].session, address)
        self.conn.execute("DROP TRIGGER fail")
        db.init_db(self.conn)
        self.assertEqual(
            subscription_store.list_subscriptions(self.conn)[0].session, "snowluma:GroupMessage:12345"
        )

"""P6 单实例锁测试：命名互斥量的互斥/幂等/上下文/跨进程可见性与进程退出回收。"""

from __future__ import annotations

import os
import subprocess
import sys
import unittest
import uuid
from pathlib import Path
from unittest import mock

from nte_auction.app import single_instance
from nte_auction.app.single_instance import (
    DEFAULT_SINGLE_INSTANCE_NAME,
    ERROR_ALREADY_EXISTS,
    SingleInstanceLock,
)


class _LockTestCase(unittest.TestCase):
    """每个测试用唯一 Local\\ 互斥名，避免污染真实应用锁；结束时统一释放。"""

    _locks: list[SingleInstanceLock]

    def setUp(self) -> None:
        self._locks = []
        self.addCleanup(self._release_locks)

    def _release_locks(self) -> None:
        for lock in reversed(self._locks):
            lock.release()

    def make_name(self, suffix: str = "main") -> str:
        """生成当前测试专用的互斥量名（Local\\ 会话命名空间 + UUID）。"""
        return f"Local\\NteAuction.Test.{uuid.uuid4().hex}.{suffix}"

    def track(self, lock: SingleInstanceLock) -> SingleInstanceLock:
        self._locks.append(lock)
        return lock


class SingleInstanceNameTest(unittest.TestCase):
    """不接触 OS 互斥量的名称与常量校验（任何平台都可运行）。"""

    def test_default_name_is_session_local_and_mentions_app(self) -> None:
        self.assertEqual(ERROR_ALREADY_EXISTS, 183)
        self.assertTrue(DEFAULT_SINGLE_INSTANCE_NAME.startswith("Local\\"))
        self.assertIn("NteAuction", DEFAULT_SINGLE_INSTANCE_NAME)
        lock: SingleInstanceLock = SingleInstanceLock()
        self.assertEqual(lock.name, DEFAULT_SINGLE_INSTANCE_NAME)
        self.assertFalse(lock.is_acquired)

    def test_name_must_be_nonempty_string_without_nul(self) -> None:
        for bad_name in ("", "   ", "\t\n", "Local\\bad\x00name"):
            with self.assertRaises(ValueError):
                SingleInstanceLock(bad_name)
        for bad_type in (None, 123, b"Local\\bytes"):
            with self.assertRaises(TypeError):
                SingleInstanceLock(bad_type)
        custom: SingleInstanceLock = SingleInstanceLock("Local\\NteAuction.Test.Custom.Name")
        self.assertEqual(custom.name, "Local\\NteAuction.Test.Custom.Name")
        self.assertFalse(custom.is_acquired)


@unittest.skipUnless(sys.platform.startswith("win"), "命名互斥量行为仅在 Windows 验证")
class SingleInstanceLockTest(_LockTestCase):
    """Windows 命名互斥量的真实内核行为。"""

    def test_second_object_is_blocked_until_holder_releases(self) -> None:
        name: str = self.make_name()
        first: SingleInstanceLock = self.track(SingleInstanceLock(name))
        second: SingleInstanceLock = self.track(SingleInstanceLock(name))
        self.assertFalse(first.is_acquired)
        self.assertFalse(second.is_acquired)
        self.assertTrue(first.acquire())
        self.assertTrue(first.is_acquired)
        self.assertFalse(second.acquire(), "同名互斥量已被占用时第二个对象必须失败")
        self.assertFalse(second.is_acquired)
        self.assertTrue(first.is_acquired, "第二个对象失败不得影响原持有者")
        first.release()
        self.assertFalse(first.is_acquired)
        self.assertTrue(second.acquire(), "持有者释放后第二个对象应可取得")
        self.assertTrue(second.is_acquired)
        self.assertFalse(first.acquire(), "第二个对象持有期间原对象也必须被阻塞")
        self.assertFalse(first.is_acquired)

    def test_same_object_acquire_and_release_are_idempotent(self) -> None:
        name: str = self.make_name()
        lock: SingleInstanceLock = self.track(SingleInstanceLock(name))
        self.assertTrue(lock.acquire())
        self.assertTrue(lock.acquire(), "同一对象重复 acquire 应幂等返回 True")
        self.assertTrue(lock.is_acquired)
        lock.release()
        self.assertFalse(lock.is_acquired)
        lock.release()
        lock.release()
        self.assertFalse(lock.is_acquired)
        # 完全释放后可重新取得，说明句柄状态已清空且没有泄漏占位。
        self.assertTrue(lock.acquire())
        self.assertTrue(lock.is_acquired)
        other: SingleInstanceLock = self.track(SingleInstanceLock(name))
        self.assertFalse(other.acquire())
        lock.release()
        self.assertTrue(other.acquire())

    def test_different_names_do_not_interfere(self) -> None:
        name_a: str = self.make_name("a")
        name_b: str = self.make_name("b")
        lock_a: SingleInstanceLock = self.track(SingleInstanceLock(name_a))
        lock_b: SingleInstanceLock = self.track(SingleInstanceLock(name_b))
        self.assertTrue(lock_a.acquire())
        self.assertTrue(lock_b.acquire(), "不同名的锁互不影响")
        self.assertTrue(lock_a.is_acquired)
        self.assertTrue(lock_b.is_acquired)
        lock_a.release()
        self.assertFalse(lock_a.is_acquired)
        self.assertTrue(lock_b.is_acquired)
        self.assertTrue(lock_a.acquire())
        third: SingleInstanceLock = self.track(SingleInstanceLock(name_a))
        self.assertFalse(third.acquire())

    def test_context_manager_releases_on_normal_and_error_exit(self) -> None:
        name: str = self.make_name()
        lock: SingleInstanceLock = self.track(SingleInstanceLock(name))
        contender: SingleInstanceLock = self.track(SingleInstanceLock(name))
        with lock as entered:
            self.assertIs(entered, lock)
            self.assertTrue(lock.is_acquired)
            self.assertFalse(contender.acquire())
        self.assertFalse(lock.is_acquired)
        self.assertTrue(contender.acquire())
        contender.release()
        with self.assertRaisesRegex(RuntimeError, "with 内异常"):
            with lock:
                self.assertTrue(lock.is_acquired)
                raise RuntimeError("with 内异常")
        self.assertFalse(lock.is_acquired, "with 块抛异常时也必须释放")
        self.assertTrue(contender.acquire())
        contender.release()

    def test_context_entry_raises_when_occupied_then_recovers_after_release(self) -> None:
        name: str = self.make_name()
        holder: SingleInstanceLock = self.track(SingleInstanceLock(name))
        contender: SingleInstanceLock = self.track(SingleInstanceLock(name))
        self.assertTrue(holder.acquire())
        with self.assertRaises(RuntimeError) as caught:
            with contender:
                self.fail("已被占用时不应进入 with 块")
        self.assertIn(name, str(caught.exception))
        self.assertFalse(contender.is_acquired)
        holder.release()
        with contender as entered:
            self.assertIs(entered, contender)
            self.assertTrue(contender.is_acquired)
        self.assertFalse(contender.is_acquired)

    def test_non_windows_acquire_raises_clear_runtime_error(self) -> None:
        name: str = self.make_name("nonwindows")
        lock: SingleInstanceLock = self.track(SingleInstanceLock(name))
        with mock.patch.object(single_instance, "_IS_WINDOWS", False):
            with self.assertRaises(RuntimeError) as caught:
                lock.acquire()
        self.assertIn("Windows", str(caught.exception))
        self.assertFalse(lock.is_acquired)
        # 恢复平台标志后同一对象仍可正常取得，失败没有留下半初始化状态。
        self.assertTrue(lock.acquire())
        self.assertTrue(lock.is_acquired)
        lock.release()

    def test_named_mutex_is_shared_across_processes_and_reclaimed_on_exit(self) -> None:
        name: str = self.make_name("xproc")
        lock: SingleInstanceLock = self.track(SingleInstanceLock(name))
        self.assertTrue(lock.acquire())
        self.assertEqual(self._run_child(name, mode="try"), "BUSY")
        lock.release()
        self.assertEqual(self._run_child(name, mode="try"), "ACQUIRED")
        # 子进程取得后不 release 直接退出：Windows 关闭其全部句柄并回收互斥量，父进程可再取得。
        self.assertEqual(self._run_child(name, mode="hold-exit"), "ACQUIRED")
        self.assertTrue(lock.acquire(), "子进程退出后命名互斥量应已被系统回收")
        self.assertTrue(lock.is_acquired)

    def _run_child(self, name: str, *, mode: str) -> str:
        """在独立 Python 子进程中尝试取得同名互斥量，返回 ACQUIRED/BUSY。"""
        source_dir: Path = Path(__file__).resolve().parents[1] / "src"
        env: dict[str, str] = dict(os.environ)
        existing: str = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = (
            str(source_dir) if not existing else str(source_dir) + os.pathsep + existing
        )
        code: str = "\n".join(
            [
                "import os",
                "import sys",
                "from nte_auction.app.single_instance import SingleInstanceLock",
                "mode = sys.argv[1]",
                "lock = SingleInstanceLock(sys.argv[2])",
                "acquired = lock.acquire()",
                "print('ACQUIRED' if acquired else 'BUSY', flush=True)",
                "if acquired and mode == 'hold-exit':",
                "    os._exit(0)",
                "lock.release()",
            ]
        )
        completed: subprocess.CompletedProcess[str] = subprocess.run(
            [sys.executable, "-c", code, mode, name],
            capture_output=True,
            text=True,
            timeout=20.0,
            env=env,
            check=False,
        )
        self.assertEqual(
            completed.returncode,
            0,
            f"子进程失败：stdout={completed.stdout!r} stderr={completed.stderr!r}",
        )
        return completed.stdout.strip()


if __name__ == "__main__":
    unittest.main()

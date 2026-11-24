import argparse
import statistics
import sys
import threading
import time as clock
from collections import Counter
from datetime import date, datetime, time, timedelta

from fastapi import HTTPException
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker

from app.config import settings
from app.models.reservation import Reservation
from app.models.resource import Resource
from app.models.scenario import Scenario
from app.models.user import User
from app.services.booking_service import create_reservation


def build_factory(threads):
    connect_args = {"check_same_thread": False} if settings.is_sqlite else {}
    engine = create_engine(
        settings.DATABASE_URL,
        pool_size=max(threads + 5, 20),
        max_overflow=0,
        pool_timeout=60,
        pool_pre_ping=True,
        connect_args=connect_args,
    )
    return engine, sessionmaker(autocommit=False, autoflush=False, bind=engine)


def ensure_tables(engine):
    insp = inspect(engine)
    missing = [name for name in ("scenarios", "resources", "reservations") if not insp.has_table(name)]
    if missing:
        print("缺少数据表: " + ", ".join(missing))
        print("请先在 backend 目录执行 python reset_db.py 初始化数据库")
        sys.exit(2)


def create_fixture(db, tag, user_count):
    users = []
    for index in range(user_count):
        user = User(
            username="conc_%s_%d" % (tag, index),
            email="conc_%s_%d@example.test" % (tag, index),
            password_hash="concurrency-check-only",
            name="并发测试用户",
            role="student",
        )
        db.add(user)
        users.append(user)
    db.flush()
    scenario = Scenario(
        name="并发抢座测试-" + tag,
        category="study_room",
        time_step_minutes=30,
        min_duration_minutes=30,
        max_duration_minutes=240,
        max_advance_days=30,
        min_advance_minutes=0,
        max_active_per_user=5,
        allow_same_day=True,
        is_active=True,
    )
    db.add(scenario)
    db.flush()
    resource = Resource(
        scenario_id=scenario.id,
        name="并发测试座位-" + tag,
        code="CONC-" + tag,
        open_start=time(8, 0),
        open_end=time(22, 0),
        is_active=True,
    )
    db.add(resource)
    db.commit()
    return scenario.id, resource.id, [user.id for user in users]


def drop_fixture(db, scenario_id, user_ids):
    scenario = db.query(Scenario).filter(Scenario.id == scenario_id).first()
    if scenario:
        db.delete(scenario)
        db.commit()
    db.query(User).filter(User.id.in_(user_ids)).delete(synchronize_session=False)
    db.commit()


def make_worker(factory, barrier, scenario_id, resource_id, user_ids, start, end, results):
    def worker(index):
        db = factory()
        try:
            db.execute(text("select 1"))
            barrier.wait()
            begin = clock.perf_counter()
            try:
                reservation = create_reservation(
                    db, User(id=user_ids[index]), scenario_id, resource_id, start, end
                )
                results.append({"kind": "success", "detail": "id=" + str(reservation.id), "ms": (clock.perf_counter() - begin) * 1000})
            except HTTPException as exc:
                db.rollback()
                results.append({"kind": "http_" + str(exc.status_code), "detail": str(exc.detail), "ms": (clock.perf_counter() - begin) * 1000})
            except Exception as exc:
                db.rollback()
                results.append({"kind": "error", "detail": type(exc).__name__ + ": " + str(exc)[:160], "ms": (clock.perf_counter() - begin) * 1000})
        finally:
            db.close()

    return worker


def measure(values):
    ordered = sorted(values)
    if not ordered:
        return "n/a"
    p95 = ordered[min(len(ordered) - 1, int(round(len(ordered) * 0.95)) - 1)]
    return "p50=%.0fms p95=%.0fms max=%.0fms" % (statistics.median(ordered), p95, ordered[-1])


def main():
    parser = argparse.ArgumentParser(description="50 线程同抢同一资源同一时段，检查是否超卖")
    parser.add_argument("--threads", type=int, default=50, help="并发线程数，默认 50")
    parser.add_argument("--rounds", type=int, default=5, help="重复轮数，默认 5")
    parser.add_argument("--keep", action="store_true", help="保留测试数据，默认跑完清理")
    args = parser.parse_args()

    if args.threads < 2:
        print("线程数至少为 2")
        sys.exit(2)

    engine, factory = build_factory(args.threads)
    ensure_tables(engine)

    dialect = settings.DATABASE_URL.split(":", 1)[0]
    print("数据库: %s   线程数: %d   轮数: %d" % (dialect, args.threads, args.rounds))
    if settings.is_sqlite:
        print("警告: SQLite 不支持 SELECT ... FOR UPDATE，悲观锁会被忽略，本结果不代表生产行为")

    tomorrow = date.today() + timedelta(days=1)
    start = datetime.combine(tomorrow, time(10, 0))
    end = datetime.combine(tomorrow, time(11, 0))
    print("目标时段: %s ~ %s" % (start.strftime("%Y-%m-%d %H:%M"), end.strftime("%H:%M")))
    print("")

    round_success = []
    oversold_rounds = []
    all_errors = Counter()
    run_tag = datetime.now().strftime("%H%M%S")

    for round_index in range(1, args.rounds + 1):
        setup = factory()
        scenario_id, resource_id, user_ids = create_fixture(setup, "%s-%d" % (run_tag, round_index), args.threads)
        setup.close()

        barrier = threading.Barrier(args.threads)
        results = []
        worker = make_worker(factory, barrier, scenario_id, resource_id, user_ids, start, end, results)
        threads = [threading.Thread(target=worker, args=(index,)) for index in range(args.threads)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        kinds = Counter(item["kind"] for item in results)
        success = kinds.get("success", 0)
        conflict = kinds.get("http_409", 0)
        elapsed = measure([item["ms"] for item in results])

        check = factory()
        booked = (
            check.query(Reservation)
            .filter(
                Reservation.resource_id == resource_id,
                Reservation.status != "cancelled",
                Reservation.start_time < end,
                Reservation.end_time > start,
            )
            .count()
        )
        check.close()

        oversold = success > 1 or booked > 1
        round_success.append(success)
        if oversold:
            oversold_rounds.append(round_index)
        if success == 0:
            oversold_rounds.append(round_index)

        print("=== 第 %d/%d 轮  scenario=%d resource=%d ===" % (round_index, args.rounds, scenario_id, resource_id))
        print("成功 %d / 409 冲突 %d / 其他失败 %d   落库预约数 %d" % (success, conflict, args.threads - success - conflict, booked))
        print("请求耗时(从放行起算) " + elapsed)
        for kind, count in kinds.items():
            if kind not in ("success", "http_409"):
                all_errors[kind] += count
                sample = next(item for item in results if item["kind"] == kind)
                print("  异常 %s x%d: %s" % (kind, count, sample["detail"]))
        print("结论: " + ("超卖或异常，期望恰好 1 个成功" if oversold else "未超卖"))
        print("")

        if not args.keep:
            cleanup = factory()
            drop_fixture(cleanup, scenario_id, user_ids)
            cleanup.close()

    print("=== 汇总 ===")
    print("成功率分布: " + str(dict(Counter(round_success))))
    print("每轮成功数: " + ", ".join(str(value) for value in round_success))
    if all_errors:
        print("异常类型: " + str(dict(all_errors)))
    if oversold_rounds:
        print("存在问题轮次: " + ", ".join(str(value) for value in oversold_rounds))
        print("判定: FAIL")
        engine.dispose()
        sys.exit(1)
    print("判定: PASS（%d 轮均恰好 1 个成功，无超卖）" % args.rounds)
    engine.dispose()


if __name__ == "__main__":
    main()
"""
定时任务调度模块，基于 APScheduler 管理抓取、总结和备份任务。
"""
from datetime import datetime

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.interval import IntervalTrigger
from apscheduler.triggers.cron import CronTrigger

from config import SUMMARY_INTERVAL_MINUTES, CRAWL_INTERVAL_SECONDS
from utils.logger import setup_logger

logger = setup_logger()


class TaskScheduler:
    """定时任务调度器，封装 APScheduler 的配置与生命周期管理。"""

    def __init__(self):
        self._scheduler = BackgroundScheduler(timezone="Asia/Shanghai")
        self._crawl_func = None
        self._summary_func = None
        self._backup_func = None

    def register_crawl_job(self, func) -> None:
        """注册消息抓取任务。"""
        self._crawl_func = func

    def register_summary_job(self, func) -> None:
        """注册 AI 总结任务。"""
        self._summary_func = func

    def register_backup_job(self, func) -> None:
        """注册数据库备份任务。"""
        self._backup_func = func

    def start(self) -> None:
        """启动所有已注册的定时任务。"""
        if self._crawl_func:
            self._scheduler.add_job(
                self._crawl_func,
                trigger=IntervalTrigger(seconds=CRAWL_INTERVAL_SECONDS),
                id="crawl_job",
                name="消息抓取",
                replace_existing=True,
            )
            logger.info("已注册抓取任务（每 %d 秒）", CRAWL_INTERVAL_SECONDS)

        if self._summary_func:
            self._scheduler.add_job(
                self._summary_func,
                trigger=IntervalTrigger(minutes=SUMMARY_INTERVAL_MINUTES),
                id="summary_job",
                name="AI 总结",
                replace_existing=True,
            )
            logger.info("已注册总结任务（每 %d 分钟）", SUMMARY_INTERVAL_MINUTES)

        if self._backup_func:
            self._scheduler.add_job(
                self._backup_func,
                trigger=CronTrigger(hour=3, minute=0),
                id="backup_job",
                name="数据库备份",
                replace_existing=True,
            )
            logger.info("已注册备份任务（每天凌晨 3:00）")

        self._scheduler.start()
        logger.info("定时调度器已启动")

    def stop(self) -> None:
        """停止所有定时任务。"""
        if self._scheduler.running:
            self._scheduler.shutdown(wait=False)
            logger.info("定时调度器已停止")

    def is_running(self) -> bool:
        return self._scheduler.running

    def get_jobs_status(self) -> list[dict]:
        """获取所有任务的状态。"""
        jobs = self._scheduler.get_jobs()
        return [
            {
                "id": job.id,
                "name": job.name,
                "next_run": str(job.next_run_time) if job.next_run_time else "N/A",
            }
            for job in jobs
        ]


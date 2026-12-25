"""日志工具 - 基于 loguru 统一封装"""
from __future__ import annotations

import sys

from loguru import logger

from app.config import get_settings

_INITIALIZED = False


def setup_logger() -> "logger":
    """初始化全局日志配置 (幂等)"""
    global _INITIALIZED
    if _INITIALIZED:
        return logger

    settings = get_settings()
    logger.remove()
    logger.add(
        sys.stderr,
        level=settings.log_level,
        format=(
            "<green>{time:YYYY-MM-DD HH:mm:ss}</green> | "
            "<level>{level: <8}</level> | "
            "<cyan>{name}</cyan>:<cyan>{function}</cyan>:<cyan>{line}</cyan> | "
            "<level>{message}</level>"
        ),
        colorize=True,
    )
    _INITIALIZED = True
    return logger


# 模块加载时即初始化
setup_logger()

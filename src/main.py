#!/usr/bin/env python3
"""
图片文件监听器：监听指定目录的新增图片文件（jpg/png），
自动用 EXIF 拍摄时间或文件修改时间重命名，
并移动到按年月分类的子文件夹中。

用法:
    python main.py <监听目录> [--output <输出目录>]

如果不指定 --output，则输出目录默认与监听目录相同。
"""

import argparse
import logging
import os
import shutil
import sys
import time
from datetime import datetime
from pathlib import Path

from watchdog.observers import Observer
from watchdog.events import FileSystemEventHandler

# 支持的图片扩展名
SUPPORTED_EXTENSIONS = {".jpg", ".jpeg", ".png"}

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger(__name__)


def get_exif_datetime(filepath: str) -> datetime | None:
    """从图片 EXIF 数据中提取拍摄时间。"""
    try:
        from PIL import Image
        from PIL.ExifTags import Base as ExifBase

        with Image.open(filepath) as img:
            exif_data = img.getexif()
            if not exif_data:
                return None

            # DateTimeOriginal 和 DateTimeDigitized 在 Exif IFD 子目录中
            exif_ifd = exif_data.get_ifd(0x8769)

            # 优先从 Exif IFD 中查找拍摄时间
            for tag_id in (ExifBase.DateTimeOriginal, ExifBase.DateTimeDigitized):
                value = exif_ifd.get(tag_id)
                if value:
                    return datetime.strptime(value, "%Y:%m:%d %H:%M:%S")

            # DateTime 在顶层 IFD 中
            value = exif_data.get(ExifBase.DateTime)
            if value:
                return datetime.strptime(value, "%Y:%m:%d %H:%M:%S")
    except ImportError:
        logger.warning("Pillow 未安装，无法读取 EXIF 信息，将使用文件修改时间")
    except Exception as e:
        logger.debug("读取 EXIF 失败: %s", e)
    return None


def get_file_datetime(filepath: str) -> datetime:
    """获取文件的修改时间。"""
    mtime = os.path.getmtime(filepath)
    return datetime.fromtimestamp(mtime)


def get_photo_datetime(filepath: str) -> datetime:
    """获取照片时间：优先 EXIF 拍摄时间，否则用文件修改时间。"""
    dt = get_exif_datetime(filepath)
    if dt:
        logger.info("使用 EXIF 拍摄时间: %s", dt)
        return dt
    dt = get_file_datetime(filepath)
    logger.info("使用文件修改时间: %s", dt)
    return dt


def generate_target_path(filepath: str, output_dir: str) -> str:
    """
    根据照片时间生成目标路径。
    格式: <output_dir>/<YYYY>/<YYYY-MM>/<YYYYMMDD_HHMMSS><ext>
    如果目标文件已存在，则在文件名后追加序号。
    """
    dt = get_photo_datetime(filepath)
    ext = Path(filepath).suffix.lower()

    # 按年月创建子目录: YYYY/YYYY-MM
    year_dir = dt.strftime("%Y")
    month_dir = dt.strftime("%Y-%m")
    target_dir = os.path.join(output_dir, year_dir, month_dir)

    # 文件名: YYYYMMDD_HHMMSS.ext
    base_name = dt.strftime("%Y%m%d_%H%M%S")
    target_path = os.path.join(target_dir, f"{base_name}{ext}")

    # 处理重名：追加序号
    counter = 1
    while os.path.exists(target_path):
        target_path = os.path.join(target_dir, f"{base_name}_{counter}{ext}")
        counter += 1

    return target_path


def process_image(filepath: str, output_dir: str) -> None:
    """处理单个图片文件：重命名并移动到分类目录。"""
    if not os.path.isfile(filepath):
        return

    ext = Path(filepath).suffix.lower()
    if ext not in SUPPORTED_EXTENSIONS:
        return

    # 等待文件写入完成
    _wait_for_file_ready(filepath)

    target_path = generate_target_path(filepath, output_dir)
    target_dir = os.path.dirname(target_path)
    os.makedirs(target_dir, exist_ok=True)

    shutil.move(filepath, target_path)
    logger.info("已处理: %s -> %s", filepath, target_path)


def _wait_for_file_ready(filepath: str, timeout: float = 10.0) -> None:
    """等待文件写入完成（文件大小不再变化）。"""
    prev_size = -1
    elapsed = 0.0
    interval = 0.5
    while elapsed < timeout:
        try:
            curr_size = os.path.getsize(filepath)
        except OSError:
            return
        if curr_size == prev_size and curr_size > 0:
            return
        prev_size = curr_size
        time.sleep(interval)
        elapsed += interval


class ImageHandler(FileSystemEventHandler):
    """监听文件系统事件，处理新增的图片文件。"""

    def __init__(self, output_dir: str):
        super().__init__()
        self.output_dir = output_dir

    def on_created(self, event):
        if event.is_directory:
            return
        ext = Path(event.src_path).suffix.lower()
        if ext in SUPPORTED_EXTENSIONS:
            logger.info("检测到新图片: %s", event.src_path)
            try:
                process_image(event.src_path, self.output_dir)
            except Exception as e:
                logger.error("处理文件失败 %s: %s", event.src_path, e)

    def on_moved(self, event):
        if event.is_directory:
            return
        ext = Path(event.dest_path).suffix.lower()
        if ext in SUPPORTED_EXTENSIONS:
            logger.info("检测到移入的图片: %s", event.dest_path)
            try:
                process_image(event.dest_path, self.output_dir)
            except Exception as e:
                logger.error("处理文件失败 %s: %s", event.dest_path, e)


def scan_existing(watch_dir: str, output_dir: str) -> None:
    """扫描监听目录中已有的图片文件并处理。"""
    count = 0
    for entry in os.scandir(watch_dir):
        if entry.is_file():
            ext = Path(entry.name).suffix.lower()
            if ext in SUPPORTED_EXTENSIONS:
                try:
                    process_image(entry.path, output_dir)
                    count += 1
                except Exception as e:
                    logger.error("处理已有文件失败 %s: %s", entry.path, e)
    if count:
        logger.info("已处理 %d 个已有图片文件", count)


def main():
    parser = argparse.ArgumentParser(
        description="监听目录中的新增图片文件，按拍摄时间重命名并分类归档"
    )
    parser.add_argument("watch_dir", help="要监听的目录路径")
    parser.add_argument(
        "--output",
        "-o",
        dest="output_dir",
        default=None,
        help="输出目录（默认与监听目录相同）",
    )
    parser.add_argument(
        "--scan",
        action="store_true",
        help="启动时先处理目录中已有的图片文件",
    )
    args = parser.parse_args()

    watch_dir = os.path.abspath(args.watch_dir)
    output_dir = os.path.abspath(args.output_dir) if args.output_dir else watch_dir

    if not os.path.isdir(watch_dir):
        logger.error("监听目录不存在: %s", watch_dir)
        sys.exit(1)

    os.makedirs(output_dir, exist_ok=True)

    logger.info("监听目录: %s", watch_dir)
    logger.info("输出目录: %s", output_dir)

    if args.scan:
        scan_existing(watch_dir, output_dir)

    handler = ImageHandler(output_dir)
    observer = Observer()
    observer.schedule(handler, watch_dir, recursive=False)
    observer.start()
    logger.info("开始监听... (按 Ctrl+C 停止)")

    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        logger.info("停止监听")
        observer.stop()
    observer.join()


if __name__ == "__main__":
    main()

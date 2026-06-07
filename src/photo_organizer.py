#!/usr/bin/env python3
"""
图片文件监听脚本
监控指定目录的新增图片文件（jpg/png），自动用 EXIF 拍摄时间或文件修改时间重命名，
并移动到按年月分类的子文件夹中。

用法:
    python photo_organizer.py [监听目录]

默认监听当前目录。
"""

import os
import sys
import shutil
import time
import logging
from datetime import datetime
from pathlib import Path

try:
    from watchdog.observers import Observer
    from watchdog.events import FileSystemEventHandler
except ImportError:
    print("请先安装 watchdog: pip install watchdog")
    sys.exit(1)

try:
    from PIL import Image
    from PIL.ExifTags import TAGS
except ImportError:
    print("请先安装 Pillow: pip install Pillow")
    sys.exit(1)


# 配置日志
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger(__name__)

# 支持的图片扩展名
SUPPORTED_EXTENSIONS = {".jpg", ".jpeg", ".png", ".JPG", ".JPEG", ".PNG"}


def get_exif_datetime(filepath: str) -> datetime | None:
    """尝试从 EXIF 数据中获取拍摄时间"""
    try:
        with Image.open(filepath) as img:
            exif_data = img._getexif()
            if not exif_data:
                return None

            # 优先使用 DateTimeOriginal (拍摄时间)
            # 其次使用 DateTimeDigitized (数字化时间)
            # 最后使用 DateTime (修改时间)
            exif = {TAGS.get(k): v for k, v in exif_data.items()}

            for tag in ("DateTimeOriginal", "DateTimeDigitized", "DateTime"):
                if tag in exif and exif[tag]:
                    dt_str = exif[tag]
                    # EXIF 时间格式: "2023:01:15 14:30:00"
                    try:
                        return datetime.strptime(dt_str, "%Y:%m:%d %H:%M:%S")
                    except ValueError:
                        continue
    except Exception as e:
        logger.debug(f"读取 EXIF 失败: {filepath} - {e}")

    return None


def get_file_datetime(filepath: str) -> datetime:
    """获取文件修改时间"""
    mtime = os.path.getmtime(filepath)
    return datetime.fromtimestamp(mtime)


def generate_unique_name(dest_dir: Path, dt: datetime, suffix: str) -> Path:
    """
    生成唯一文件名，格式: YYYYMMDD_HHMMSS[_N].ext
    如果同名文件已存在，自动追加序号。
    """
    base_name = dt.strftime("%Y%m%d_%H%M%S")
    dest_path = dest_dir / f"{base_name}{suffix}"

    counter = 1
    while dest_path.exists():
        dest_path = dest_dir / f"{base_name}_{counter}{suffix}"
        counter += 1

    return dest_path


def process_image(filepath: str, watch_dir: Path) -> Path | None:
    """处理单个图片文件：获取时间、重命名、移动到年月子目录

    返回目标路径（如果成功移动），否则返回 None。
    """
    filepath = Path(filepath).resolve()

    # 检查文件是否存在且是支持的格式
    if not filepath.exists():
        return None
    if filepath.suffix.lower() not in {".jpg", ".jpeg", ".png"}:
        return None

    # 获取时间：优先 EXIF，否则用文件修改时间
    dt = get_exif_datetime(str(filepath))
    if dt:
        logger.info(f"使用 EXIF 时间: {dt.strftime('%Y-%m-%d %H:%M:%S')}")
    else:
        dt = get_file_datetime(str(filepath))
        logger.info(f"使用文件修改时间: {dt.strftime('%Y-%m-%d %H:%M:%S')}")

    # 构建目标目录: 监听根目录/YYYY/MM/
    watch_dir = watch_dir.resolve()
    year_month_dir = watch_dir / dt.strftime("%Y") / dt.strftime("%m")
    year_month_dir.mkdir(parents=True, exist_ok=True)

    # 生成唯一文件名
    suffix = filepath.suffix.lower()
    dest_path = generate_unique_name(year_month_dir, dt, suffix)

    # 如果文件已在目标位置，跳过
    if filepath == dest_path:
        return None

    # 移动文件
    try:
        shutil.move(str(filepath), str(dest_path))
        logger.info(f"已移动: {filepath.name} -> {dest_path.relative_to(watch_dir)}")
        return dest_path
    except Exception as e:
        logger.error(f"移动文件失败: {filepath} -> {dest_path} - {e}")
        return None


class ImageEventHandler(FileSystemEventHandler):
    """监听文件创建和移动事件"""

    def __init__(self, watch_dir: Path):
        super().__init__()
        self.watch_dir = watch_dir.resolve()
        # 用于去重：短时间内同一文件可能触发多次事件
        self._processed: set[str] = set()
        # 脚本自身移动产生的目标路径，避免重复处理
        self._self_moved: set[str] = set()

    def _is_in_watch_root(self, path: str) -> bool:
        """判断文件是否直接在监听根目录下（而非子目录中）"""
        return Path(path).resolve().parent == self.watch_dir

    def _should_process(self, path: str) -> bool:
        """判断是否需要处理该文件"""
        ext = Path(path).suffix.lower()
        if ext not in {".jpg", ".jpeg", ".png"}:
            return False

        resolved = str(Path(path).resolve())
        if resolved in self._processed:
            return False
        if resolved in self._self_moved:
            return False

        return True

    def _wait_for_stable(self, filepath: str, timeout: float = 5.0, interval: float = 0.2) -> bool:
        """等待文件大小稳定（确保写入完成）"""
        try:
            prev_size = -1
            start = time.time()
            while time.time() - start < timeout:
                try:
                    curr_size = os.path.getsize(filepath)
                except OSError:
                    return False
                if curr_size == prev_size and curr_size > 0:
                    return True
                prev_size = curr_size
                time.sleep(interval)
        except Exception:
            pass
        return False

    def on_created(self, event):
        if event.is_directory:
            return
        # 只处理直接在监听根目录下的文件
        if not self._is_in_watch_root(event.src_path):
            return
        if not self._should_process(event.src_path):
            return

        resolved = str(Path(event.src_path).resolve())

        # 等待文件写入完成
        if not self._wait_for_stable(event.src_path):
            logger.warning(f"文件可能未写入完成，跳过: {event.src_path}")
            return

        self._processed.add(resolved)
        logger.info(f"检测到新图片: {event.src_path}")
        dest = process_image(event.src_path, self.watch_dir)
        if dest:
            self._self_moved.add(str(dest.resolve()))

    def on_moved(self, event):
        """处理文件移入事件（如从其他目录拖拽过来）"""
        if event.is_directory:
            return
        # 只处理直接移入监听根目录的文件
        if not self._is_in_watch_root(event.dest_path):
            return
        if not self._should_process(event.dest_path):
            return

        resolved = str(Path(event.dest_path).resolve())

        if not self._wait_for_stable(event.dest_path):
            logger.warning(f"文件可能未写入完成，跳过: {event.dest_path}")
            return

        self._processed.add(resolved)
        logger.info(f"检测到移入图片: {event.dest_path}")
        dest = process_image(event.dest_path, self.watch_dir)
        if dest:
            self._self_moved.add(str(dest.resolve()))


def process_existing_images(directory: Path):
    """处理目录中已有的图片文件"""
    count = 0
    for filepath in directory.iterdir():
        if filepath.is_file() and filepath.suffix.lower() in {".jpg", ".jpeg", ".png"}:
            logger.info(f"处理已有文件: {filepath.name}")
            process_image(str(filepath), directory)
            count += 1
    if count > 0:
        logger.info(f"已处理 {count} 个已有文件")


def main():
    # 解析参数
    if len(sys.argv) > 1:
        watch_dir = sys.argv[1]
    else:
        watch_dir = os.getcwd()

    watch_dir = os.path.abspath(watch_dir)

    if not os.path.isdir(watch_dir):
        print(f"错误: 目录不存在 - {watch_dir}")
        sys.exit(1)

    watch_dir_path = Path(watch_dir)

    print(f"图片整理工具")
    print(f"监听目录: {watch_dir}")
    print(f"支持格式: JPG, JPEG, PNG")
    print(f"命名规则: YYYYMMDD_HHMMSS.ext")
    print(f"分类规则: YYYY/MM/ 子目录")
    print()

    # 先处理已有文件
    process_existing_images(watch_dir_path)

    # 开始监听新文件
    print(f"正在监听新文件... (Ctrl+C 退出)")

    event_handler = ImageEventHandler(watch_dir_path)
    observer = Observer()
    observer.schedule(event_handler, watch_dir, recursive=False)
    observer.start()

    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\n停止监听")
        observer.stop()

    observer.join()


if __name__ == "__main__":
    main()

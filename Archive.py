import os
import shutil
import re
import logging
from pathlib import Path
from datetime import datetime
from PIL import Image, UnidentifiedImageError
from PIL.ExifTags import TAGS
import hashlib
import concurrent.futures
import threading
import time
import subprocess
import json
from typing import Optional, Tuple

# 设置日志记录
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
    handlers=[
        logging.FileHandler("media_organizer.log", encoding='utf-8'),
        logging.StreamHandler()
    ]
)
logger = logging.getLogger(__name__)

# 增加 Pillow 的图像大小限制
Image.MAX_IMAGE_PIXELS = None  # 禁用解压缩炸弹检查

# 全局变量用于线程安全
processed_hashes_lock = threading.Lock()
processed_hashes = set()
processed_files_count = 0
skipped_files_count = 0
error_files_count = 0
counter_lock = threading.Lock()

def setup_logging(verbose=False):
    """设置日志级别"""
    if verbose:
        logger.setLevel(logging.DEBUG)
    else:
        logger.setLevel(logging.INFO)

def calculate_file_hash(file_path, chunk_size=8192):
    """
    计算文件的MD5哈希值，用于检测重复文件
    """
    hash_md5 = hashlib.md5()
    try:
        with open(file_path, "rb") as f:
            for chunk in iter(lambda: f.read(chunk_size), b""):
                hash_md5.update(chunk)
        return hash_md5.hexdigest()
    except (IOError, OSError) as e:
        logger.error(f"计算文件哈希时出错 {file_path}: {e}")
        return None

def extract_time_from_filename(filename):
    """
    从文件名中尝试提取时间信息，支持多种常见日期时间格式
    返回 datetime 对象，如果提取失败则返回 None
    """
    patterns = [
        # 优先尝试匹配带时间部分的完整日期时间：YYYYMMDD HHMMSS 或 YYYYMMDDHHMMSS
        (r'\b(20\d{2})(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])[-_.]?([01]\d|2[0-3])?[-_.]?([0-5]\d)?[-_.]?([0-5]\d)?\b', '%Y%m%d%H%M%S'),
        # 然后匹配纯日期部分：YYYYMMDD 或 YYYY-MM-DD 等
        (r'\b(20\d{2})[-_.]?(0[1-9]|1[0-2])[-_.]?(0[1-9]|[12]\d|3[01])\b', '%Y%m%d'),
        # 再然后匹配年月：YYYY-MM 或 YYYYMM
        (r'\b(20\d{2})[-_.]?(0[1-9]|1[0-2])\b', '%Y%m'),
        # 最后匹配只有年份：YYYY
        (r'\b(20\d{2})\b', '%Y')
    ]
    
    for pattern, date_format in patterns:
        match = re.search(pattern, filename)
        if match:
            # 提取所有组并过滤掉None，然后拼接成一个连续的数字字符串
            groups = [g for g in match.groups() if g is not None]
            date_str = ''.join(groups)
            try:
                # 根据格式字符串的长度来截取日期字符串，避免因部分匹配导致转换失败
                return datetime.strptime(date_str[:len(date_format)], date_format)
            except ValueError:
                continue
    return None

def get_exif_data(image):
    """
    提取图片的EXIF数据
    """
    try:
        exif_data = image._getexif()
        if exif_data:
            return {TAGS.get(tag, tag): value for tag, value in exif_data.items()}
    except (AttributeError, KeyError, IndexError) as e:
        logger.debug(f"提取EXIF数据时出错: {e}")
    return None

def get_exif_time(exif_data):
    """
    从EXIF数据中提取时间信息
    """
    time_tags = ['DateTimeOriginal', 'DateTimeDigitized', 'DateTime']
    for time_tag in time_tags:
        if time_tag in exif_data:
            exif_time_str = exif_data[time_tag]
            try:
                # 处理不同格式的EXIF时间字符串
                if isinstance(exif_time_str, str):
                    # 尝试不同的分隔符
                    if ':' in exif_time_str:
                        return datetime.strptime(exif_time_str, '%Y:%m:%d %H:%M:%S')
                    elif '-' in exif_time_str:
                        return datetime.strptime(exif_time_str, '%Y-%m-%d %H:%M:%S')
                elif hasattr(exif_time_str, 'decode'):
                    exif_time_str = exif_time_str.decode('utf-8')
                    if ':' in exif_time_str:
                        return datetime.strptime(exif_time_str, '%Y:%m:%d %H:%M:%S')
            except (ValueError, TypeError) as e:
                logger.debug(f"解析EXIF时间失败 {time_tag}={exif_time_str}: {e}")
                continue
    return None

def get_heic_exif_time(file_path):
    """
    专门处理HEIC文件的EXIF时间提取
    使用exiftool命令行工具（如果可用）
    """
    try:
        # 检查exiftool是否可用
        result = subprocess.run(['exiftool', '-ver'], capture_output=True, text=True, timeout=10)
        if result.returncode != 0:
            logger.debug("exiftool不可用，无法提取HEIC文件的EXIF数据")
            return None
            
        # 使用exiftool提取HEIC文件的创建时间
        cmd = [
            'exiftool', 
            '-CreateDate', 
            '-DateTimeOriginal', 
            '-FileModifyDate', 
            '-json', 
            str(file_path)
        ]
        
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        if result.returncode == 0:
            exif_data = json.loads(result.stdout)
            if exif_data and len(exif_data) > 0:
                file_data = exif_data[0]
                
                # 尝试不同的时间字段
                time_fields = ['CreateDate', 'DateTimeOriginal', 'FileModifyDate']
                for field in time_fields:
                    if field in file_data:
                        time_str = file_data[field]
                        try:
                            # 尝试不同的时间格式
                            time_formats = [
                                '%Y:%m:%d %H:%M:%S',
                                '%Y:%m:%d %H:%M:%S%z',
                                '%Y-%m-%d %H:%M:%S',
                                '%Y-%m-%d %H:%M:%S%z'
                            ]
                            
                            for time_format in time_formats:
                                try:
                                    return datetime.strptime(time_str, time_format), f"HEIC EXIF ({field})"
                                except ValueError:
                                    continue
                        except (ValueError, TypeError) as e:
                            logger.debug(f"解析HEIC EXIF时间失败 {field}={time_str}: {e}")
                            continue
    except (subprocess.TimeoutExpired, subprocess.SubprocessError, FileNotFoundError, json.JSONDecodeError) as e:
        logger.debug(f"使用exiftool提取HEIC EXIF数据失败: {e}")
    
    return None

def get_file_time(file_path) -> Tuple[Optional[datetime], str]:
    """
    获取文件时间，优先级: EXIF > 文件名 > 文件系统时间
    返回(datetime对象, 时间来源描述)
    """
    file_path = Path(file_path)
    filename = file_path.name

    # 特殊处理HEIC文件
    if file_path.suffix.lower() in ['.heic', '.heif']:
        heic_time = get_heic_exif_time(file_path)
        if heic_time:
            return heic_time

    # 1. 尝试从EXIF数据获取（针对图片）
    if file_path.suffix.lower() in ['.jpg', '.jpeg', '.tiff', '.png', '.heic', '.heif', '.bmp', '.webp']:
        try:
            with Image.open(file_path) as img:
                exif_data = get_exif_data(img)
                if exif_data:
                    exif_time = get_exif_time(exif_data)
                    if exif_time:
                        return exif_time, "EXIF"
        except (UnidentifiedImageError, AttributeError, ValueError, KeyError, OSError, Image.DecompressionBombError) as e:
            logger.debug(f"从EXIF获取时间失败 {file_path}: {e}")
            # 对于超大图像，跳过EXIF提取，尝试其他方法
            pass

    # 2. 尝试从文件名中提取时间
    filename_time = extract_time_from_filename(filename)
    if filename_time:
        return filename_time, "Filename"

    # 3. 回退到文件系统时间（优先修改时间，其次创建时间）
    try:
        stat = file_path.stat()
        mtime = stat.st_mtime  # 修改时间
        ctime = stat.st_ctime  # 创建时间
        
        # 优先返回修改时间
        if mtime > 0:
            return datetime.fromtimestamp(mtime), "File Modification Time"
        else:
            return datetime.fromtimestamp(ctime), "File Creation Time"
    except OSError as e:
        logger.error(f"获取文件系统时间失败 {file_path}: {e}")
        return None, "Unknown"

def should_skip_directory(path, skip_patterns):
    """
    检查是否应该跳过该目录
    """
    path_str = str(path).lower()
    for pattern in skip_patterns:
        if re.search(pattern, path_str):
            return True
    return False

def process_file(file_path, destination_path, file_action, min_file_size, dry_run, skip_patterns):
    """
    处理单个文件的函数，用于多线程处理
    """
    global processed_files_count, skipped_files_count, error_files_count
    
    # 检查文件扩展名
    media_extensions = ['.jpg', '.jpeg', '.png', '.heic', '.heif', '.tiff', '.bmp', '.webp', '.gif', 
                       '.mp4', '.mov', '.avi', '.mkv', '.wmv', '.flv', '.webm', '.3gp', '.m4v',
                       '.cr2', '.arw', '.nef', '.dng', '.raf', '.orf', '.rw2']
    
    if file_path.suffix.lower() not in media_extensions:
        return False
    
    # 检查文件大小
    try:
        if min_file_size > 0 and file_path.stat().st_size < min_file_size:
            logger.debug(f"跳过小文件: {file_path} (大小: {file_path.stat().st_size} 字节)")
            with counter_lock:
                skipped_files_count += 1
            return False
    except OSError as e:
        logger.error(f"获取文件大小失败 {file_path}: {e}")
        with counter_lock:
            error_files_count += 1
        return False
    
    # 检查是否应该跳过该文件（位于系统目录中）
    if skip_patterns is None:
        skip_patterns = [r'\$recycle\.bin', r'system volume information', r'\.trash', r'\.stfolder']
    
    if should_skip_directory(file_path.parent, skip_patterns):
        logger.debug(f"跳过系统目录中的文件: {file_path}")
        with counter_lock:
            skipped_files_count += 1
        return False
    
    # 获取文件时间
    try:
        file_time, time_source = get_file_time(file_path)
    except Exception as e:
        logger.error(f"获取文件时间时出错 {file_path}: {e}")
        file_time, time_source = None, "Error"
    
    if file_time:
        # 创建年月格式目录
        year_month = file_time.strftime("%Y-%m")
        target_dir = destination_path / year_month
    else:
        # 无法获取时间的文件
        target_dir = destination_path / "未知日期"
        logger.warning(f"无法获取文件时间: {file_path}")
    
    # 计算文件哈希值（用于检测重复文件）
    file_hash = calculate_file_hash(file_path)
    
    # 检查是否重复文件
    with processed_hashes_lock:
        if file_hash and file_hash in processed_hashes:
            logger.info(f"跳过重复文件: {file_path}")
            with counter_lock:
                skipped_files_count += 1
            return False
            
        if file_hash:
            processed_hashes.add(file_hash)
    
    # 创建目标目录
    target_dir.mkdir(parents=True, exist_ok=True)
    
    # 处理目标文件路径
    target_file_path = target_dir / file_path.name
    
    # 处理同名文件
    counter = 1
    original_stem = file_path.stem
    suffix = file_path.suffix
    while target_file_path.exists():
        # 检查是否是完全相同的文件（通过哈希值）
        existing_hash = calculate_file_hash(target_file_path)
        if existing_hash and file_hash and existing_hash == file_hash:
            logger.info(f"跳过重复文件: {file_path} (已存在于: {target_file_path})")
            with counter_lock:
                skipped_files_count += 1
            return False
        
        target_file_path = target_dir / f"{original_stem}_{counter}{suffix}"
        counter += 1
    
    # 执行文件操作（移动或复制）
    try:
        if dry_run:
            logger.info(f"[试运行] 将{'移动' if file_action == 'move' else '复制'}: {file_path} -> {target_file_path} (时间来源: {time_source})")
        else:
            if file_action == 'move':
                shutil.move(str(file_path), str(target_file_path))
            else:  # copy
                shutil.copy2(str(file_path), str(target_file_path))
            logger.info(f"已{'移动' if file_action == 'move' else '复制'}: {file_path} -> {target_file_path} (时间来源: {time_source})")
        
        with counter_lock:
            processed_files_count += 1
        
        # 每处理100个文件输出一次进度
        if processed_files_count % 100 == 0:
            logger.info(f"已处理 {processed_files_count} 个文件，跳过 {skipped_files_count} 个文件，错误 {error_files_count} 个文件")
            
    except (OSError, shutil.Error) as e:
        logger.error(f"{'移动' if file_action == 'move' else '复制'}文件失败: {file_path} -> {target_file_path}, 错误: {e}")
        with counter_lock:
            error_files_count += 1
        return False
    
    return True

def organize_media_by_year_month(source_roots, destination_root, file_action='move', 
                                skip_patterns=None, min_file_size=0, dry_run=False, max_workers=None):
    """
    主函数：遍历多个源目录，根据时间移动文件到按年月分类的目标目录
    
    参数:
        source_roots: 源目录列表
        destination_root: 目标根目录
        file_action: 文件操作方式 'move' 或 'copy'
        skip_patterns: 要跳过的目录模式列表
        min_file_size: 最小文件大小（字节），小于此值的文件将被忽略
        dry_run: 试运行模式，只显示将要执行的操作而不实际执行
        max_workers: 最大线程数，默认为None（使用CPU核心数*2）
    """
    global processed_files_count, skipped_files_count, error_files_count
    processed_files_count = 0
    skipped_files_count = 0
    error_files_count = 0
    processed_hashes.clear()
    
    if skip_patterns is None:
        skip_patterns = [r'\$recycle\.bin', r'system volume information', r'\.trash', r'\.stfolder']
    
    destination_path = Path(destination_root)
    
    # 确保目标目录存在
    destination_path.mkdir(parents=True, exist_ok=True)
    
    # 收集所有需要处理的文件
    all_files = []
    for source_root in source_roots:
        source_path = Path(source_root)
        if not source_path.exists():
            logger.warning(f"源目录不存在，跳过: {source_root}")
            continue
            
        logger.info(f"正在收集文件从源目录: {source_root}")
        
        # 递归遍历所有文件
        for file_path in source_path.rglob('*'):
            # 跳过目录
            if file_path.is_dir():
                if should_skip_directory(file_path, skip_patterns):
                    logger.debug(f"跳过系统目录: {file_path}")
                    continue
                continue
            
            # 添加到处理列表
            all_files.append(file_path)
    
    logger.info(f"总共找到 {len(all_files)} 个文件需要处理")
    
    # 设置线程池
    if max_workers is None:
        max_workers = min(32, (os.cpu_count() or 1) * 2)
    
    # 使用线程池处理文件
    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
        # 提交所有任务
        futures = []
        for file_path in all_files:
            future = executor.submit(
                process_file, 
                file_path, 
                destination_path, 
                file_action, 
                min_file_size, 
                dry_run, 
                skip_patterns
            )
            futures.append(future)
        
        # 等待所有任务完成
        for future in concurrent.futures.as_completed(futures):
            try:
                future.result()
            except Exception as e:
                logger.error(f"处理文件时发生错误: {e}")
                with counter_lock:
                    error_files_count += 1
    
    logger.info(f"处理完成! 总共处理: {processed_files_count} 个文件, 跳过: {skipped_files_count} 个文件, 错误: {error_files_count} 个文件")
    return processed_files_count, skipped_files_count, error_files_count

def get_user_confirmation(prompt):
    """
    获取用户确认
    """
    while True:
        response = input(f"{prompt} (y/n): ").strip().lower()
        if response in ['y', 'yes']:
            return True
        elif response in ['n', 'no']:
            return False
        else:
            print("请输入 y 或 n")

def check_exiftool_available():
    """
    检查exiftool是否可用
    """
    try:
        result = subprocess.run(['exiftool', '-ver'], capture_output=True, text=True, timeout=5)
        return result.returncode == 0
    except (subprocess.TimeoutExpired, subprocess.SubprocessError, FileNotFoundError):
        return False

def main():
    """
    主函数：用户交互入口
    """
    print("=== 媒体文件按年月归档工具 ===")
    print("支持多源目录，按年月自动整理图片和视频文件\n")
    
    # 检查exiftool是否可用（用于HEIC文件）
    exiftool_available = check_exiftool_available()
    if not exiftool_available:
        print("警告: exiftool未安装，HEIC文件的EXIF时间提取可能受限")
        print("建议安装exiftool以获得更好的HEIC文件支持:")
        print("Windows: 下载并安装 from https://exiftool.org/")
        print("macOS: brew install exiftool")
        print("Linux: sudo apt install libimage-exiftool-perl")
        print()
    
    # 获取多个源目录
    source_input = input("请输入源目录路径（多个路径用分号;分隔）: ").strip()
    source_roots = [path.strip() for path in source_input.split(';') if path.strip()]
    
    if not source_roots:
        print("错误：未输入有效的源目录路径！")
        return
    
    destination_root = input("请输入目标目录路径: ").strip()
    
    # 验证源目录
    valid_source_roots = []
    for source_root in source_roots:
        if not os.path.exists(source_root):
            print(f"警告：源目录不存在 - {source_root}")
            if get_user_confirmation("是否继续？（将跳过此目录）"):
                continue
            else:
                return
        valid_source_roots.append(source_root)
    
    if not valid_source_roots:
        print("错误：没有有效的源目录！")
        return
    
    # 创建目标目录
    try:
        os.makedirs(destination_root, exist_ok=True)
    except OSError as e:
        print(f"创建目标目录失败: {e}")
        return
    
    # 选择操作方式
    print("\n请选择文件操作方式:")
    print("1. 移动文件（从源位置移除）")
    print("2. 复制文件（保留源文件）")
    print("3. 试运行（只显示将要执行的操作而不实际执行）")
    
    choice = input("请输入选项 (1/2/3, 默认为1): ").strip()
    if choice == '2':
        file_action = 'copy'
        dry_run = False
    elif choice == '3':
        file_action = 'move'
        dry_run = True
    else:
        file_action = 'move'
        dry_run = False
    
    # 设置最小文件大小
    min_size_input = input("请输入最小文件大小 (KB，小于此值的文件将被忽略，默认为0): ").strip()
    try:
        min_file_size = int(min_size_input) * 1024 if min_size_input else 0
    except ValueError:
        print("输入无效，将使用默认值0")
        min_file_size = 0
    
    # 设置线程数
    max_workers_input = input("请输入最大线程数 (默认为CPU核心数*2): ").strip()
    try:
        max_workers = int(max_workers_input) if max_workers_input else None
    except ValueError:
        print("输入无效，将使用默认值")
        max_workers = None
    
    # 设置详细日志
    verbose_input = input("是否显示详细日志？(y/n, 默认为n): ").strip().lower()
    verbose = verbose_input in ['y', 'yes']
    setup_logging(verbose)
    
    print(f"\n开始整理文件... 共 {len(valid_source_roots)} 个源目录")
    print(f"操作模式: {'试运行' if dry_run else file_action}")
    print(f"线程数: {max_workers if max_workers else '自动(CPU核心数*2)'}")
    
    if not dry_run and file_action == 'move':
        if not get_user_confirmation("警告：此操作将移动文件（从原位置删除）。是否继续？"):
            print("操作已取消")
            return
    
    start_time = time.time()
    processed, skipped, errors = organize_media_by_year_month(
        valid_source_roots, 
        destination_root, 
        file_action=file_action,
        min_file_size=min_file_size,
        dry_run=dry_run,
        max_workers=max_workers
    )
    end_time = time.time()
    
    elapsed_time = end_time - start_time
    print(f"\n所有文件整理完成！耗时: {elapsed_time:.2f} 秒")
    print(f"处理: {processed} 个文件, 跳过: {skipped} 个文件, 错误: {errors} 个文件")
    
    if errors > 0:
        print("注意：有一些文件处理失败，请查看日志文件 media_organizer.log 了解详情")

if __name__ == "__main__":
    main()
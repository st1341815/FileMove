import os
import re
import logging
from tqdm import tqdm

def convert_size(size_bytes):
    """
    将文件大小（字节）转换为人类可读的格式（KB、MB、GB等）
    
    参数:
        size_bytes (int): 文件大小（字节）
        
    返回:
        str: 人类可读的文件大小字符串
    """
    if size_bytes == 0:
        return "0B"
    
    size_names = ["B", "KB", "MB", "GB", "TB"]
    i = 0
    while size_bytes >= 1024 and i < len(size_names) - 1:
        size_bytes /= 1024.0
        i += 1
    
    return f"{size_bytes:.2f}{size_names[i]}"

def get_file_size(file_path):
    """
    获取文件大小（字节和人类可读格式）
    
    参数:
        file_path (str): 文件路径
        
    返回:
        tuple: (字节大小, 人类可读格式)
    """
    try:
        size_bytes = os.path.getsize(file_path)
        return size_bytes, convert_size(size_bytes)
    except OSError:
        return 0, "0B"

def setup_logging():
    """配置日志系统"""
    logger = logging.getLogger()
    logger.setLevel(logging.INFO)
    
    # 清除任何现有的处理器
    if logger.hasHandlers():
        logger.handlers.clear()
    
    # 创建格式化器
    formatter = logging.Formatter('%(asctime)s - %(levelname)s - %(message)s')
    
    # 文件处理器
    file_handler = logging.FileHandler('file_cleanup.log', encoding='utf-8')
    file_handler.setLevel(logging.INFO)
    file_handler.setFormatter(formatter)
    
    # 控制台处理器
    console_handler = logging.StreamHandler()
    console_handler.setLevel(logging.INFO)
    console_handler.setFormatter(formatter)
    
    # 添加处理器
    logger.addHandler(file_handler)
    logger.addHandler(console_handler)
    
    return logger

def get_directory_from_user():
    """通过交互式输入获取要扫描的目录"""
    default_dir = os.path.expanduser('~')
    user_input = input(f"请输入要扫描的目录路径 (默认为用户主目录 '{default_dir}'): ").strip()
    
    if not user_input:
        return default_dir
    
    if os.path.isdir(user_input):
        return user_input
    else:
        print(f"警告: 目录 '{user_input}' 不存在，将使用默认目录 '{default_dir}'")
        return default_dir

def confirm_action():
    """确认是否执行删除操作"""
    response = input("是否确实要执行删除操作？(y/N): ").strip().lower()
    return response == 'y'

def find_duplicate_file_pairs(directory, logger):
    """
    在指定目录及其子目录中查找所有符合 '*_1.*' 模式的文件
    """
    duplicate_files = []
    pattern = re.compile(r'(.+)_1(\.[^.]+)$')
    
    logger.info(f"开始扫描目录: {directory}")
    print(f"正在扫描目录: {directory}")
    
    # 获取所有文件列表
    all_files = []
    for root, dirs, files in os.walk(directory):
        for filename in files:
            all_files.append((root, filename))
    
    # 使用tqdm显示扫描进度
    with tqdm(total=len(all_files), desc="扫描文件", unit="file") as pbar:
        for root, filename in all_files:
            match = pattern.match(filename)
            if match:
                original_filename = match.group(1) + match.group(2)
                duplicate_file_path = os.path.join(root, filename)
                original_file_path = os.path.join(root, original_filename)
                duplicate_files.append((original_file_path, duplicate_file_path))
            
            pbar.update(1)
    
    return duplicate_files

def display_all_duplicate_pairs(duplicate_pairs):
    """显示所有找到的重复文件对，包括文件大小信息"""
    if not duplicate_pairs:
        print("未找到符合 '*_1.*' 模式的重复文件。")
        return
    
    print(f"\n找到了 {len(duplicate_pairs)} 对可能的重复文件:")
    print("=" * 100)
    
    for i, (orig_path, dup_path) in enumerate(duplicate_pairs, 1):
        orig_name = os.path.basename(orig_path)
        dup_name = os.path.basename(dup_path)
        
        # 获取文件大小信息
        orig_size_bytes, orig_size_readable = get_file_size(orig_path) if os.path.exists(orig_path) else (0, "不存在")
        dup_size_bytes, dup_size_readable = get_file_size(dup_path) if os.path.exists(dup_path) else (0, "不存在")
        
        print(f"{i:3d}. {orig_name} ({orig_size_readable}) <-> {dup_name} ({dup_size_readable})")
        print(f"     原始: {orig_path}")
        print(f"     重复: {dup_path}")
        
        # 显示大小比较信息
        if os.path.exists(orig_path) and os.path.exists(dup_path):
            if orig_size_bytes > dup_size_bytes:
                size_diff = orig_size_bytes - dup_size_bytes
                print(f"     大小比较: 原始文件较大 (相差 {convert_size(size_diff)})")
            elif dup_size_bytes > orig_size_bytes:
                size_diff = dup_size_bytes - orig_size_bytes
                print(f"     大小比较: 重复文件较大 (相差 {convert_size(size_diff)})")
            else:
                print(f"     大小比较: 两个文件大小相同")
        print()

def handle_duplicates(duplicate_pairs, logger):
    """
    处理找到的重复文件对：比较文件大小，保留较大的文件，删除较小的
    """
    if not duplicate_pairs:
        logger.info("未找到需要处理的重复文件")
        return 0, 0
    
    deleted_count = 0
    skipped_count = 0
    
    logger.info(f"开始处理 {len(duplicate_pairs)} 对重复文件")
    print(f"开始处理 {len(duplicate_pairs)} 对重复文件...")
    
    # 使用tqdm显示处理进度
    with tqdm(duplicate_pairs, desc="处理文件", unit="pair") as pbar:
        for original_path, duplicate_path in pbar:
            if not os.path.exists(original_path) or not os.path.exists(duplicate_path):
                logger.warning(f"文件对不完整: 原始文件 '{original_path}' 或重复文件 '{duplicate_path}' 不存在")
                skipped_count += 1
                continue
            
            try:
                # 获取文件大小[1,6](@ref)
                size_original, size_original_readable = get_file_size(original_path)
                size_duplicate, size_duplicate_readable = get_file_size(duplicate_path)
                
                if size_original > size_duplicate:
                    os.remove(duplicate_path)
                    logger.info(f"保留原始文件: {original_path} ({size_original_readable}), 删除: {duplicate_path} ({size_duplicate_readable})")
                    deleted_count += 1
                elif size_duplicate > size_original:
                    os.remove(original_path)
                    os.rename(duplicate_path, original_path)
                    logger.info(f"保留重复文件并重命名: {duplicate_path} ({size_duplicate_readable}) -> {original_path}, 删除原始文件")
                    deleted_count += 1
                else:
                    os.remove(duplicate_path)
                    logger.info(f"文件大小相同，保留原始文件: {original_path} ({size_original_readable}), 删除: {duplicate_path} ({size_duplicate_readable})")
                    deleted_count += 1
                    
            except Exception as e:
                logger.error(f"处理文件对时出错: {original_path} 和 {duplicate_path} - {str(e)}")
                skipped_count += 1
                print(f"错误处理文件对: {str(e)}")
    
    return deleted_count, skipped_count

def main():
    """主函数"""
    logger = setup_logging()
    
    try:
        # 获取目录
        directory = get_directory_from_user()
        
        # 查找重复文件
        duplicate_pairs = find_duplicate_file_pairs(directory, logger)
        
        if not duplicate_pairs:
            print("未找到符合 '*_1.*' 模式的重复文件。")
            return
        
        # 显示所有找到的重复文件对，包括大小信息
        display_all_duplicate_pairs(duplicate_pairs)
        
        # 确认操作
        if not confirm_action():
            print("操作已取消")
            logger.info("用户取消了操作")
            return
        
        # 处理重复文件
        deleted, skipped = handle_duplicates(duplicate_pairs, logger)
        
        # 输出结果摘要
        print(f"\n处理完成! 删除了 {deleted} 个文件，跳过了 {skipped} 个文件。")
        logger.info(f"处理完成! 删除了 {deleted} 个文件，跳过了 {skipped} 个文件。")
        
    except KeyboardInterrupt:
        print("\n用户中断操作")
        logger.warning("用户中断操作")
    except Exception as e:
        logger.error(f"程序执行出错: {str(e)}")
        print(f"程序执行出错: {str(e)}")

if __name__ == "__main__":
    main()
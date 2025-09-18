#!/usr/bin/env python3
import os
import hashlib
import logging
from pathlib import Path
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
import threading
import time
from tqdm import tqdm

class InteractiveFileDeduplicator:
    def __init__(self):
        """初始化交互式文件去重器"""
        self.file_index = defaultdict(list)
        self.lock = threading.Lock()
        self.processed_files = 0
        self.total_size = 0
        self.duplicate_groups = 0
        self.files_to_process = []
        self.logger = None
        self.progress_bar = None
        
    def setup_logging(self, log_file=None):
        """配置日志系统"""
        self.logger = logging.getLogger('FileDeduplicator')
        self.logger.setLevel(logging.DEBUG)
        
        # 创建格式化器
        formatter = logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s')
        
        # 控制台处理器
        console_handler = logging.StreamHandler()
        console_handler.setLevel(logging.INFO)
        console_handler.setFormatter(formatter)
        
        # 文件处理器（如果指定了日志文件）
        if log_file:
            file_handler = logging.FileHandler(log_file, encoding='utf-8')
            file_handler.setLevel(logging.DEBUG)
            file_handler.setFormatter(formatter)
            self.logger.addHandler(file_handler)
        
        self.logger.addHandler(console_handler)
        self.logger.info("日志系统初始化完成")
        
    def get_user_input(self):
        """获取用户输入的参数"""
        print("=" * 60)
        print("🔍 交互式多线程文件去重工具（增强版）")
        print("=" * 60)
        
        # 获取要扫描的目录
        directories_input = input("请输入要扫描的目录路径（多个目录用逗号分隔）: ").strip()
        if not directories_input:
            self.logger.error("未输入任何目录，程序退出。")
            return False
            
        self.directories = [dir_path.strip() for dir_path in directories_input.split(",")]
        
        # 获取文件类型限制
        file_types_input = input("请输入要处理的文件类型（例如 jpg,png,mp4,mov，留空则处理所有文件）: ").strip()
        self.extensions = [ext.strip().lower() for ext in file_types_input.split(",")] if file_types_input else None
        
        # 获取要排除的文件类型
        skip_types_input = input("请输入要排除的文件类型（例如 tmp,log，留空则不排除）: ").strip()
        self.skip_extensions = [ext.strip().lower() for ext in skip_types_input.split(",")] if skip_types_input else None
        
        # 获取线程数
        threads_input = input(f"请输入线程数（默认推荐 {os.cpu_count() * 2}，按回车使用默认值）: ").strip()
        self.max_workers = int(threads_input) if threads_input else os.cpu_count() * 2
        
        # 日志文件设置
        log_file_input = input("请输入日志文件路径（留空则只输出到控制台）: ").strip()
        self.setup_logging(log_file_input if log_file_input else None)
        
        # 试运行确认
        dry_run_input = input("是否启用试运行模式？(y/N): ").strip().lower()
        self.dry_run = dry_run_input in ['y', 'yes', '是']
        
        if self.dry_run:
            self.logger.info("注意：试运行模式已启用，不会实际删除任何文件。")
            
        # 确认执行
        confirm = input("是否开始扫描并处理重复文件？(Y/n): ").strip().lower()
        if confirm in ['n', 'no', '否']:
            self.logger.info("操作已取消。")
            return False
            
        return True

    def calculate_file_hash(self, file_path, chunk_size=65536):
        """
        计算文件的SHA-256哈希值（多线程安全）
        :param file_path: 文件路径
        :param chunk_size: 读取块大小
        :return: 文件的十六进制哈希字符串
        """
        hash_sha256 = hashlib.sha256()
        try:
            with open(file_path, 'rb') as f:
                for chunk in iter(lambda: f.read(chunk_size), b''):
                    hash_sha256.update(chunk)
            return hash_sha256.hexdigest()
        except (IOError, PermissionError) as e:
            self.logger.error(f"错误读取文件 {file_path}: {e}")
            return None

    def process_file(self, file_path):
        """
        处理单个文件：计算哈希并添加到索引中
        :param file_path: 文件路径
        """
        file_hash = self.calculate_file_hash(file_path)
        if file_hash is None:
            return
        
        file_size = os.path.getsize(file_path)
        
        with self.lock:
            self.file_index[file_hash].append(file_path)
            self.processed_files += 1
            self.total_size += file_size
            # 更新进度条
            if self.progress_bar:
                self.progress_bar.update(1)
                self.progress_bar.set_postfix_str(f"已处理: {self.processed_files}")

    def find_duplicates(self):
        """
        查找指定目录中的重复文件（多线程版本）
        :return: 一个字典，键为哈希值，值为具有该哈希的文件路径列表
        """
        if self.skip_extensions is None:
            skip_extensions = []
        else:
            skip_extensions = [ext.lower().strip('.') for ext in self.skip_extensions]
        
        extensions = None
        if self.extensions is not None:
            extensions = [ext.lower().strip('.') for ext in self.extensions]
        
        # 收集所有需要处理的文件
        file_paths = []
        for directory in self.directories:
            path_obj = Path(directory)
            if not path_obj.exists() or not path_obj.is_dir():
                self.logger.warning(f"目录 {directory} 不存在或不是一个目录，跳过。")
                continue
                
            # 递归遍历所有文件和子目录
            for file_path in path_obj.rglob('*'):
                if not file_path.is_file():
                    continue
                    
                # 处理扩展名过滤
                file_ext = file_path.suffix.lower().strip('.')
                if extensions is not None and file_ext not in extensions:
                    continue
                if file_ext in skip_extensions:
                    continue
                    
                file_paths.append(str(file_path))
        
        self.files_to_process = file_paths
        total_files = len(file_paths)
        
        if total_files == 0:
            self.logger.warning("未找到符合条件的文件。")
            return {}
            
        self.logger.info(f"找到 {total_files} 个文件需要处理，使用 {self.max_workers} 个线程...")
        
        # 创建进度条
        self.progress_bar = tqdm(total=total_files, desc="计算文件哈希", unit="file")
        
        # 使用线程池处理文件
        with ThreadPoolExecutor(max_workers=self.max_workers) as executor:
            # 提交所有任务
            future_to_file = {executor.submit(self.process_file, file_path): file_path for file_path in file_paths}
            
            # 处理完成的任务
            for future in as_completed(future_to_file):
                try:
                    future.result()  # 获取结果，如果有异常会在这里抛出
                except Exception as e:
                    file_path = future_to_file[future]
                    self.logger.error(f"处理文件 {file_path} 时出错: {e}")
        
        # 关闭进度条
        self.progress_bar.close()
        
        # 只返回那些有重复文件的组（列表长度>1）
        duplicates = {hash_val: files for hash_val, files in self.file_index.items() if len(files) > 1}
        self.duplicate_groups = len(duplicates)
        
        self.logger.info(f"扫描完成，发现 {self.duplicate_groups} 组重复文件。")
        return duplicates

    def remove_duplicates(self, duplicates):
        """
        删除重复文件，保留最早版本（基于修改时间）
        :param duplicates: 重复文件字典
        :return: 释放的空间大小（字节）
        """
        total_freed = 0
        processed_groups = 0
        
        # 创建删除进度条
        delete_progress = tqdm(total=len(duplicates), desc="处理重复文件", unit="group")
        
        for hash_val, files in duplicates.items():
            processed_groups += 1
            delete_progress.update(1)
            delete_progress.set_postfix_str(f"处理组: {processed_groups}/{len(duplicates)}")
            
            # 按修改时间排序，最早的在前
            files_sorted_by_time = sorted(files, key=lambda x: os.path.getmtime(x))
            oldest_file = files_sorted_by_time[0]
            
            # 记录重复组信息
            self.logger.info(f"重复组 {processed_groups}: {len(files)} 个文件, 最早文件: {oldest_file}")
            
            # 要删除的是除最早文件外的所有文件
            to_remove = files_sorted_by_time[1:]
            
            for file_to_remove in to_remove:
                file_size = os.path.getsize(file_to_remove)
                if not self.dry_run:
                    try:
                        os.remove(file_to_remove)
                        self.logger.info(f"已删除: {file_to_remove}")
                        total_freed += file_size
                    except Exception as e:
                        self.logger.error(f"删除失败 {file_to_remove}: {e}")
                else:
                    self.logger.info(f"(试运行) 将删除: {file_to_remove}")
                    total_freed += file_size
        
        delete_progress.close()
        return total_freed

    def run(self):
        """运行去重流程"""
        try:
            if not self.get_user_input():
                return
                
            self.logger.info("开始扫描文件...")
            start_time = time.time()
            
            # 查找重复文件
            duplicates = self.find_duplicates()
            
            scan_time = time.time() - start_time
            self.logger.info(f"扫描完成，耗时: {scan_time:.2f} 秒")
            self.logger.info(f"处理文件数: {self.processed_files}")
            self.logger.info(f"发现重复组: {self.duplicate_groups}")
            
            if not duplicates:
                self.logger.info("未找到重复文件。")
                return
                
            # 显示重复文件信息
            self.logger.info("重复文件组摘要:")
            for i, (hash_val, files) in enumerate(duplicates.items(), 1):
                oldest_file = min(files, key=lambda x: os.path.getmtime(x))
                self.logger.info(f"组 {i}: {len(files)} 个重复文件, 最早文件: {oldest_file}")
                
            if not self.dry_run:
                confirm = input("\n是否确认删除这些重复文件？(y/N): ").strip().lower()
                if confirm not in ['y', 'yes', '是']:
                    self.logger.info("操作已取消。")
                    return
            
            # 删除重复文件
            self.logger.info("开始处理重复文件...")
            start_time = time.time()
            
            freed_space = self.remove_duplicates(duplicates)
            
            process_time = time.time() - start_time
            
            # 输出结果
            self.logger.info("=" * 60)
            self.logger.info("操作完成！")
            self.logger.info(f"总处理时间: {scan_time + process_time:.2f} 秒")
            self.logger.info(f"扫描时间: {scan_time:.2f} 秒")
            self.logger.info(f"处理时间: {process_time:.2f} 秒")
            self.logger.info(f"处理文件总数: {self.processed_files}")
            self.logger.info(f"发现重复组: {self.duplicate_groups}")
            self.logger.info(f"释放空间: {freed_space / (1024**3):.2f} GB")
            
            if self.dry_run:
                self.logger.info("注意：此次为试运行模式，未实际删除任何文件。")
            self.logger.info("=" * 60)
            
        except KeyboardInterrupt:
            self.logger.warning("用户中断操作。")
            if self.progress_bar:
                self.progress_bar.close()
        except Exception as e:
            self.logger.error(f"程序执行出错: {e}", exc_info=True)
        finally:
            # 确保进度条被关闭
            if hasattr(self, 'progress_bar') and self.progress_bar:
                self.progress_bar.close()

def main():
    """主函数"""
    deduplicator = InteractiveFileDeduplicator()
    deduplicator.run()

if __name__ == '__main__':
    main()
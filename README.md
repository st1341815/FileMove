# FileMove
图片,视频，去重，在根据最后去重的情况，做归档。

第一步先用Deduplication_file name_1.py，去除多次复制过程的名字后增加_1的文件；
第二步用Deduplication.py去重，主要使用的哈希算法判断重复，另外增加了文件
第三步使用Archive.py进行文件归档，按照文件的eixf时间，文件名时间，创建时间，最后修改时间

---
area: tool
visibility: public
category: 性能分析
tags:
  - 工具
---
# Tracy

开源的逐帧性能分析器（[wolfpld/tracy](https://github.com/wolfpld/tracy)）。`Tracy.exe` 是界面，`capture.exe` 命令行抓取，`csvexport.exe` 导出统计。

## 版本要对应

工具要和 trace 的 minor 版本相同，旧版 `csvexport` 读新格式会直接崩溃（退出码 0xC0000409，没有报错信息）。看文件头判断版本：`tlZ\x04`（LZ4）后面是明文 `tracy` 加 3 字节版本号，例如 `74 72 61 63 79 00 09 00` 是 0.9.0。

## 导出统计

```text
csvexport.exe -e <trace>           # 每个 zone 的自身耗时
csvexport.exe <trace>              # 含子调用的总耗时
csvexport.exe -f <关键字> <trace>   # 只看名字包含关键字的 zone（-c 区分大小写，-u 逐次列出）
```

- 列：`name,src_file,src_line,total_ns,total_perc,counts,mean_ns,min_ns,max_ns,std_ns`。
- 不按线程拆分，`total_perc` 的基数不直观，只用来排序。看线程分布、时间线和单帧尖峰要用 `Tracy.exe`。
- 按帧折算：找一个每帧只执行一次的主循环 zone，用它的次数当帧数，每帧耗时 = 总耗时 / 帧数。

## 解读注意

- 对脚本语言逐个调用插桩时，大量小函数的开销会被放大；同时开着覆盖率采集会放大得更多。估算线上开销前先确认采集条件。
- 对比两份 trace 时，机器、多开数量和采集条件要一致。

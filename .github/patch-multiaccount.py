#!/usr/bin/env python3
# 「10 个账号登录」的 CI 构建期源码注入（原理见 turrit-multiaccount 逆向报告，
# 与 TAuxiliary 共存的机理见 TA-MULTIACCOUNT-CONFLICT.md 的 A 方案）。
#
# 用法: python3 patch-multiaccount.py [仓库根目录，默认当前目录]
#
# 设计: 仓库源码与上游保持一致，补丁只在 CI 构建机上临时打入，
# 这样 Sync fork 永远不冲突。每个锚点都断言唯一命中，锚点失效
# （上游改了这块代码）时脚本以非零码退出让构建失败，绝不静默跳过。
#
# 官方多账号是槽位数组架构：UserConfig.MAX_ACCOUNT_COUNT 决定槽位数，
# 按账号分的单例数组、存储目录（files/accountN/）、通知 id/组/channel
# 后缀、推送 other_uids 遍历全部以它为界。
#
# 但字段值本身不能改成 10：TAuxiliary Beta 启动期反射读
# MAX_ACCOUNT_COUNT 并按它遍历账号槽，它对官方宿主的整条路径按官方
# 上限 4 写和测，读到 10 打开即闪退（2026-12-22 二分实测：仅横幅版
# +TA 不崩，加 10 账号版 +TA 崩）。所以本补丁：
#   - MAX_ACCOUNT_COUNT 保持官方 4、MAX_ACCOUNT_DEFAULT_COUNT 保持 3，
#     给 TA 反射读，遍历回到它测过的官方路径；
#   - 新增 MAX_ACCOUNT_COUNT_INTERNAL = 10，宿主内部扩容走它；
#   - 全仓 Java 源码除字段声明行外，MAX_ACCOUNT_COUNT 引用全部替换为
#     MAX_ACCOUNT_COUNT_INTERNAL（计数断言，见下方 EXPECTED_*），
#     数组/循环/目录/通知/推送遍历全部按 10 走，数据隔离不变。
# 代价：TA 只认前 4 个槽，槽 >=4 的账号 TA 不预加载配置，高槽上
# TA 功能是否完整需实测。
#
# native 侧必须同步扩容（2026-12-23 run #7 崩溃定罪，见
# RUN7-CRASH-AUDIT.md）：Java 逐槽 native 调用循环（setLangCode/
# setRegId/setSystemLangCode/setProxySettings）按内部常量走到
# account=5..9，而 native tgnet/Defines.h 的 MAX_ACCOUNT_COUNT 宏
# 只有 5，jniEnv[5] 等静态数组越界写堆，ART 堆损坏随机崩溃
# （implicit suspend check / GC 栈遍历野指针），与 TA 无关。
# 所以本补丁同时改 native 两处：Defines.h 宏 5 -> 10（jni 内引用
# 全走宏：jniEnv 数组声明/定义、TgNetWrapper delegate 初始化循环，
# 2026-12-23 全仓核查仅此 4 处）；ConnectionsManager::getInstance
# 是写死 switch 0..4 + default 返回 instance4，不走宏，必须补
# case 5..9，否则高槽账号全部落到 instance4 共用一条连接。
#
# 另外删掉三个添加入口的 Premium 预留判断（无 Premium 时扣掉
# MAX-DEFAULT 个空槽并弹 LimitReachedBottomSheet），使 10 个槽位全部
# 免费可用；资料页的 Premium 宣传文案行一并去掉，getMaxAccountCount()
# 改为返回内部常量，避免文案数字与实际不一致。设置搜索里的添加入口
# （ProfileActivity）本来就没有 Premium 检查，扩容后自动可用，无需改动。
# 注意设置主页（SettingsActivity，截图里账号列表所在页）上游只有账号
# 切换列表、没有添加行，添加行只在资料页（UserInfoActivity）/底栏长按/
# 退出页；用户在设置页找不到入口（2026-12-23 真机反馈），故在设置页
# 账号区补一行「添加账号」（id 1002，避开屏蔽补丁的 1001），条件与
# 点击逻辑与其它入口一致：已激活数 < 内部常量 10 才显示，找空槽登录。
import os
import re
import sys

ROOT = sys.argv[1] if len(sys.argv) > 1 else '.'
JAVA = os.path.join(ROOT, 'TMessagesProj/src/main/java/org/telegram')

# 全仓替换的计数断言（基线：上游 13.4.6/7421，4a0740dc；
# 2026-12-23 run #6 CI 全仓扫描实测校准）。
# 上游原文共 201 处 \bMAX_ACCOUNT_COUNT\b / 96 个 Java 文件，扣除：
# 字段声明行 1 处、注释行 2 处（CacheControlActivity、
# LanguageSelectActivity 各 1 处已注释掉的循环，不替换）、
# 三个添加入口随 Premium 预留块删除的 3 处，应替换 195 处 / 94 文件。
# 注意基线不能只靠 GitHub 代码搜索：搜索索引漏掉大文件（本地基线
# 最大 334KB），MessagesController、LaunchActivity、Theme 等 11 个
# 大文件里的 34 处真引用（单例数组、账号遍历）搜不到，初版计数
# 161/83 因此在 CI 失败。校准方法：git tree 列全仓 Java 文件，
# 对索引外大文件逐个取原文计数，34/11 与 CI 实测差值吻合。
# 上游增删引用时计数变化，构建直接失败提醒人工核对，绝不静默漏改
# （漏改一处就是该处按 4 走，可能截断高槽账号）。
EXPECTED_REPLACEMENTS = 195
EXPECTED_FILES = 94
# 替换后残留的 \bMAX_ACCOUNT_COUNT\b 只应剩声明行 + 2 处注释 = 3。
EXPECTED_RESIDUAL = 3

# 词边界确保不误伤 MAX_ACCOUNT_DEFAULT_COUNT（下划线是词字符，
# \bMAX_ACCOUNT_COUNT\b 不会匹配 MAX_ACCOUNT_DEFAULT_COUNT，
# 也不会匹配替换后的 MAX_ACCOUNT_COUNT_INTERNAL）。
PATTERN = re.compile(r'\bMAX_ACCOUNT_COUNT\b')
DECLARATION = '    public final static int MAX_ACCOUNT_COUNT = 4;'


def read(path):
    with open(path, encoding='utf-8') as f:
        return f.read()


def write(path, text):
    with open(path, 'w', encoding='utf-8') as f:
        f.write(text)


def replace_once(text, old, new, label):
    n = text.count(old)
    if n != 1:
        raise SystemExit(f'补丁失败 [{label}]: 锚点命中 {n} 次（应为 1），上游可能已改动这块代码')
    return text.replace(old, new)


def assert_absent(text, marker, label):
    if marker in text:
        raise SystemExit(f'补丁失败 [{label}]: 已存在标记 {marker!r}，疑似重复打补丁')


# ---------- 1. 三个添加入口: 删 Premium 预留判断 ----------
# 先做这步：被删块里各含 1 处 MAX_ACCOUNT_COUNT 引用，随块删除，
# 不进后面的全仓替换计数。MainTabsActivity（底栏头像长按账号选择器）
# 与 LogoutActivity 缩进相同，区别只在弹 LimitReachedBottomSheet 的
# 写法；UserInfoActivity（资料页）缩进少一级。
ENTRANCES = [
    ('ui/MainTabsActivity.java', '                ', 'showDialog(new LimitReachedBottomSheet(this, getContext(), TYPE_ACCOUNTS, currentAccount, null));'),
    ('ui/UserInfoActivity.java', '            ', 'showDialog(new LimitReachedBottomSheet(this, getContext(), TYPE_ACCOUNTS, currentAccount, null));'),
    ('ui/LogoutActivity.java', '                ', None),  # 两行写法，单独拼
]
for rel, ind, sheet_line in ENTRANCES:
    path = os.path.join(JAVA, rel)
    s = read(path)
    assert_absent(s, '[multiaccount]', rel)
    if sheet_line is not None:
        sheet_block = f'{ind}    {sheet_line}\n'
    else:
        sheet_block = (
            f'{ind}    LimitReachedBottomSheet limitReachedBottomSheet = new LimitReachedBottomSheet(this, getContext(), TYPE_ACCOUNTS, currentAccount, null);\n'
            f'{ind}    showDialog(limitReachedBottomSheet);\n'
        )
    old = (
        f'{ind}if (!UserConfig.hasPremiumOnAccounts()) {{\n'
        f'{ind}    freeAccounts -= (UserConfig.MAX_ACCOUNT_COUNT - UserConfig.MAX_ACCOUNT_DEFAULT_COUNT);\n'
        f'{ind}}}\n'
        f'{ind}if (freeAccounts > 0 && availableAccount != null) {{\n'
        f'{ind}    presentFragment(new LoginActivity(availableAccount));\n'
        f'{ind}}} else if (!UserConfig.hasPremiumOnAccounts()) {{\n'
        + sheet_block +
        f'{ind}}}\n'
    )
    new = (
        f'{ind}// [multiaccount] 10 个槽位全部免费可用，不做 Premium 预留\n'
        f'{ind}if (freeAccounts > 0 && availableAccount != null) {{\n'
        f'{ind}    presentFragment(new LoginActivity(availableAccount));\n'
        f'{ind}}}\n'
    )
    s = replace_once(s, old, new, f'{rel} add-account entrance')
    write(path, s)
    print(f'patched {rel}')

# ---------- 2. UserInfoActivity: 去掉「开通 Premium 加更多账号」宣传行 ----------
# 10 个槽位已免费，再显示 AddAccountInfo 宣传文案会误导；改为普通 shadow 分隔。
path = os.path.join(JAVA, 'ui/UserInfoActivity.java')
s = read(path)
s = replace_once(
    s,
    '            if (!UserConfig.hasPremiumOnAccounts()) {\n'
    '                final int moreAccounts = Math.max(0, UserConfig.getMaxAccountCount() - UserConfig.getActivatedAccountsCount());\n',
    '            if (false) { // [multiaccount] 10 个账号已免费，不再显示 Premium 加账号宣传\n'
    '                final int moreAccounts = Math.max(0, UserConfig.getMaxAccountCount() - UserConfig.getActivatedAccountsCount());\n',
    'UserInfoActivity premium promo')
write(path, s)
print('patched UserInfoActivity.java (promo)')

# ---------- 3. 全仓 Java: MAX_ACCOUNT_COUNT -> MAX_ACCOUNT_COUNT_INTERNAL ----------
# 跳过字段声明行与整行注释（// 或 * 开头）；字符串字面量里没有同名
# 文本（基线已逐处核对），若上游新增，计数断言会先失败提醒人工判断。
total_replaced = 0
files_changed = 0
for dirpath, dirnames, filenames in os.walk(ROOT):
    dirnames[:] = [d for d in dirnames if d not in ('.git', 'build')]
    for name in filenames:
        if not name.endswith('.java'):
            continue
        path = os.path.join(dirpath, name)
        s = read(path)
        if 'MAX_ACCOUNT_COUNT_INTERNAL' in s:
            raise SystemExit(f'补丁失败 [全仓替换]: {path} 已含 MAX_ACCOUNT_COUNT_INTERNAL，疑似重复打补丁')
        out_lines = []
        replaced_here = 0
        for line in s.splitlines(keepends=True):
            stripped = line.strip()
            if line.rstrip('\r\n') == DECLARATION or stripped.startswith('//') or stripped.startswith('*'):
                out_lines.append(line)
                continue
            new_line, n = PATTERN.subn('MAX_ACCOUNT_COUNT_INTERNAL', line)
            replaced_here += n
            out_lines.append(new_line)
        if replaced_here:
            write(path, ''.join(out_lines))
            total_replaced += replaced_here
            files_changed += 1
            print(f'  {os.path.relpath(path, ROOT)}: {replaced_here}')
print(f'全仓替换: {total_replaced} 处 / {files_changed} 文件')
if total_replaced != EXPECTED_REPLACEMENTS or files_changed != EXPECTED_FILES:
    raise SystemExit(
        f'补丁失败 [全仓替换计数]: 实际 {total_replaced} 处 / {files_changed} 文件，'
        f'预期 {EXPECTED_REPLACEMENTS} 处 / {EXPECTED_FILES} 文件，上游引用已增删，需人工核对后更新计数')

# 残留断言: 只剩声明行 + 2 处注释
residual = 0
for dirpath, dirnames, filenames in os.walk(ROOT):
    dirnames[:] = [d for d in dirnames if d not in ('.git', 'build')]
    for name in filenames:
        if name.endswith('.java'):
            residual += len(PATTERN.findall(read(os.path.join(dirpath, name))))
print(f'残留 MAX_ACCOUNT_COUNT: {residual} 处（声明行 + 注释）')
if residual != EXPECTED_RESIDUAL:
    raise SystemExit(
        f'补丁失败 [残留断言]: 残留 {residual} 处，预期 {EXPECTED_RESIDUAL} 处（声明行 + 2 处注释）')

# ---------- 3.5 SettingsActivity: 设置页账号区补「添加账号」行 ----------
# 放在全仓替换之后：新代码直接引用内部常量，不进替换计数；重复运行
# 时全仓替换步会因已含内部常量先报错，不会二次注入。
path = os.path.join(JAVA, 'ui/SettingsActivity.java')
s = read(path)
assert_absent(s, '[multiaccount]', 'SettingsActivity')
s = replace_once(
    s,
    '        if (accountNumbers.size() > 0) {\n'
    '            items.add(UItem.asHeader(getString(R.string.SettingsAccounts)));\n'
    '            for (int i = 0; i < accountNumbers.size(); ++i) {\n'
    '                items.add(AccountCell.Factory.of(i, accountNumbers.get(i)));\n'
    '            }\n'
    '            items.add(UItem.asShadow(null));\n'
    '        }\n',
    '        // [multiaccount] 设置页账号区补添加入口，上游此页只有切换列表\n'
    '        if (accountNumbers.size() > 0 || UserConfig.getActivatedAccountsCount() < UserConfig.MAX_ACCOUNT_COUNT_INTERNAL) {\n'
    '            items.add(UItem.asHeader(getString(R.string.SettingsAccounts)));\n'
    '            for (int i = 0; i < accountNumbers.size(); ++i) {\n'
    '                items.add(AccountCell.Factory.of(i, accountNumbers.get(i)));\n'
    '            }\n'
    '            if (UserConfig.getActivatedAccountsCount() < UserConfig.MAX_ACCOUNT_COUNT_INTERNAL) {\n'
    '                items.add(SettingCell.Factory.of(1002, IconBackgroundColors.BLUE.top, IconBackgroundColors.BLUE.bottom, R.drawable.outline_add_account, getString(R.string.AddAccount)));\n'
    '            }\n'
    '            items.add(UItem.asShadow(null));\n'
    '        }\n',
    'SettingsActivity add-account row')
s = replace_once(
    s,
    '        switch (item.id) {\n'
    '            case 1:\n',
    '        switch (item.id) {\n'
    '            case 1002: { // [multiaccount] 添加账号：找空槽进登录页，与资料页入口一致\n'
    '                Integer availableAccount = null;\n'
    '                for (int a = UserConfig.MAX_ACCOUNT_COUNT_INTERNAL - 1; a >= 0; a--) {\n'
    '                    if (!UserConfig.getInstance(a).isClientActivated()) {\n'
    '                        availableAccount = a;\n'
    '                        break;\n'
    '                    }\n'
    '                }\n'
    '                if (availableAccount != null) {\n'
    '                    presentFragment(new LoginActivity(availableAccount));\n'
    '                }\n'
    '                break;\n'
    '            }\n'
    '            case 1:\n',
    'SettingsActivity add-account click')
write(path, s)
print('patched SettingsActivity.java (add-account row)')

# ---------- 4. UserConfig: 字段保持官方值，新增内部常量，文案函数返回内部常量 ----------
path = os.path.join(JAVA, 'messenger/UserConfig.java')
s = read(path)
assert_absent(s, '[multiaccount]', 'UserConfig')
s = replace_once(
    s,
    '    public final static int MAX_ACCOUNT_DEFAULT_COUNT = 3;\n'
    '    public final static int MAX_ACCOUNT_COUNT = 4;\n',
    '    public final static int MAX_ACCOUNT_DEFAULT_COUNT = 3;\n'
    '    public final static int MAX_ACCOUNT_COUNT = 4; // [multiaccount] 保持官方值，TAuxiliary 反射读此字段\n'
    '    public final static int MAX_ACCOUNT_COUNT_INTERNAL = 10; // [multiaccount] 宿主内部槽位数，全仓引用已改走此常量\n',
    'UserConfig constants')
s = replace_once(
    s,
    '    public static int getMaxAccountCount() {\n'
    '        return hasPremiumOnAccounts() ? 5 : 3;\n'
    '    }\n',
    '    public static int getMaxAccountCount() {\n'
    '        return MAX_ACCOUNT_COUNT_INTERNAL; // [multiaccount] 文案数字与实际槽位数一致\n'
    '    }\n',
    'UserConfig getMaxAccountCount')
write(path, s)
print('patched UserConfig.java')

# ---------- 5. native: Defines.h 宏 5 -> 10，getInstance 补 case 5..9 ----------
# Java 循环上限已扩到 10，native 不同步扩容就是越界写堆（见文件头）。
path = os.path.join(ROOT, 'TMessagesProj/jni/tgnet/Defines.h')
s = read(path)
assert_absent(s, '[multiaccount]', 'Defines.h')
s = replace_once(
    s,
    '#define MAX_ACCOUNT_COUNT 5\n',
    '#define MAX_ACCOUNT_COUNT 10 // [multiaccount] 与 Java 内部槽位数一致，原官方值 5\n',
    'Defines.h MAX_ACCOUNT_COUNT')
write(path, s)
print('patched tgnet/Defines.h')

path = os.path.join(ROOT, 'TMessagesProj/jni/tgnet/ConnectionsManager.cpp')
s = read(path)
assert_absent(s, '[multiaccount]', 'ConnectionsManager.cpp')
s = replace_once(
    s,
    '        case 4:\n'
    '        default:\n'
    '            static ConnectionsManager instance4(4);\n'
    '            return instance4;\n',
    '        case 4: {\n'
    '            static ConnectionsManager instance4(4);\n'
    '            return instance4;\n'
    '        }\n'
    '        // [multiaccount] 高槽账号各有独立 native 实例，原官方 switch 只到 4\n'
    '        case 5: {\n'
    '            static ConnectionsManager instance5(5);\n'
    '            return instance5;\n'
    '        }\n'
    '        case 6: {\n'
    '            static ConnectionsManager instance6(6);\n'
    '            return instance6;\n'
    '        }\n'
    '        case 7: {\n'
    '            static ConnectionsManager instance7(7);\n'
    '            return instance7;\n'
    '        }\n'
    '        case 8: {\n'
    '            static ConnectionsManager instance8(8);\n'
    '            return instance8;\n'
    '        }\n'
    '        case 9:\n'
    '        default: {\n'
    '            static ConnectionsManager instance9(9);\n'
    '            return instance9;\n'
    '        }\n',
    'ConnectionsManager getInstance cases 5-9')
write(path, s)
print('patched tgnet/ConnectionsManager.cpp')
print('ALL PATCHES OK')

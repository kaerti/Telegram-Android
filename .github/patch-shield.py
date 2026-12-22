#!/usr/bin/env python3
# 「消息屏蔽」的 CI 构建期源码注入（照 Turrit 原理自研简化版，见 turrit-shield 逆向报告）。
#
# 用法: python3 patch-shield.py [仓库根目录，默认当前目录]
#
# 设计: 仓库源码与上游保持一致，补丁只在 CI 构建机上临时打入，
# 这样 Sync fork 永远不冲突。每个锚点都断言唯一命中，锚点失效
# （上游改了这块代码）时脚本以非零码退出让构建失败，绝不静默跳过。
# 新增类文件若已存在同样报错，防二次打补丁。
#
# 功能范围（与 Turrit 的差异）:
# - 做: 总开关、全局关键词表（子串包含、忽略大小写，范围可切群组/频道）、
#   当前会话专属关键词（长按消息「选词屏蔽」拖选添加，按 dialog_id 存）、
#   指定用户屏蔽名单、聊天内命中消息塌陷隐藏（1px 空行）、通知文本遮罩、
#   规则只存本地 SharedPreferences 并按账号（clientUserId）隔离。
# - 不做: AI 广告过滤、多套方案、规则同步服务器。
# 拦截点只有显示层两处 + 搜索结果一处，不改入库/未读/角标：
# ChatActivity adapter 的 getItemViewType 同步评估（加载/新消息/编辑/删除
# 都经 adapter 重绑，自动覆盖；聊天内过滤列表同 adapter 一并覆盖）、
# NotificationsController 两个拼通知文本的入口、MessagesSearchAdapter 数据层剔除。
# 自己发的消息、私聊、日期行不屏蔽（与 Turrit 一致）。
import os
import sys

ROOT = sys.argv[1] if len(sys.argv) > 1 else '.'
JAVA = os.path.join(ROOT, 'TMessagesProj/src/main/java/org/telegram')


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


def write_new_file(path, content, label):
    if os.path.exists(path):
        raise SystemExit(f'补丁失败 [{label}]: {path} 已存在，疑似重复打补丁或上游新增同名类')
    write(path, content)
    print(f'created {os.path.relpath(path, ROOT)}')


# ======================================================================
# 新增类 1: KaertiShield —— 规则存储 + 同步评估（org.telegram.messenger）
# ======================================================================
KAERTI_SHIELD_JAVA = r'''package org.telegram.messenger;

import android.content.Context;
import android.content.SharedPreferences;
import android.text.TextUtils;

import org.telegram.tgnet.TLRPC;

import java.util.ArrayList;
import java.util.Collection;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;

/**
 * [shield] 消息屏蔽（照 Turrit 原理自研简化版）：总开关 + 单套关键词表 +
 * 指定用户名单，本地 SharedPreferences 存储、按账号 clientUserId 隔离。
 * 只在显示层生效：聊天内命中行塌陷隐藏、通知文本遮罩、搜索结果剔除；
 * 不删消息、不改入库与未读。自己发的消息、私聊、日期行不屏蔽。
 */
public final class KaertiShield {

    /** ChatActivity adapter 中命中消息的塌陷行 view type（官方未占用负数段）。 */
    public static final int VIEW_TYPE = -1000;
    /** 通知里命中消息的遮罩文本。 */
    public static final String MASKED_TEXT = "已屏蔽的消息";
    private static final int MAX_KEYWORDS = 200;
    private static final String PREFS_NAME = "kaerti_shield";

    private KaertiShield() {
    }

    private static class Config {
        long uid;
        boolean enabled;
        boolean inGroups = true;
        boolean inChannels = true;
        final ArrayList<String> keywords = new ArrayList<>();
        final LinkedHashSet<Long> blockedUsers = new LinkedHashSet<>();
        /** 当前会话专属关键词：dialog_id -> 词表（选词屏蔽「当前会话」范围）。 */
        final LinkedHashMap<Long, ArrayList<String>> dialogKeywords = new LinkedHashMap<>();
    }

    // 槽位上限写死 10：不引用 UserConfig.MAX_ACCOUNT_COUNT（该字段保持官方 4
    // 给 TAuxiliary 反射读，见 patch-multiaccount.py），也不引用内部常量
    // （10 账号补丁可单独关掉，那时内部常量不存在、会编译失败）。
    private static final Config[] CACHE = new Config[10];

    private static SharedPreferences prefs() {
        return ApplicationLoader.applicationContext.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE);
    }

    private static synchronized Config config(int account) {
        if (account < 0 || account >= CACHE.length) {
            account = 0;
        }
        long uid = UserConfig.getInstance(account).getClientUserId();
        Config cached = CACHE[account];
        if (cached != null && cached.uid == uid) {
            return cached;
        }
        Config config = new Config();
        config.uid = uid;
        SharedPreferences preferences = prefs();
        String suffix = "_" + uid;
        config.enabled = preferences.getBoolean("enabled" + suffix, false);
        config.inGroups = preferences.getBoolean("in_groups" + suffix, true);
        config.inChannels = preferences.getBoolean("in_channels" + suffix, true);
        String words = preferences.getString("keywords" + suffix, "");
        if (!TextUtils.isEmpty(words)) {
            for (String word : words.split("\n")) {
                word = word.trim();
                if (!word.isEmpty() && !config.keywords.contains(word)) {
                    config.keywords.add(word);
                }
            }
        }
        String users = preferences.getString("blocked_users" + suffix, "");
        if (!TextUtils.isEmpty(users)) {
            for (String id : users.split(",")) {
                try {
                    long userId = Long.parseLong(id.trim());
                    if (userId != 0) {
                        config.blockedUsers.add(userId);
                    }
                } catch (NumberFormatException ignore) {
                }
            }
        }
        // 会话专属词表：每行 "dialogId\t关键词"（关键词入库前已去掉换行/制表符）
        String dialogWords = preferences.getString("dialog_keywords" + suffix, "");
        if (!TextUtils.isEmpty(dialogWords)) {
            for (String line : dialogWords.split("\n")) {
                int tab = line.indexOf('\t');
                if (tab <= 0) {
                    continue;
                }
                try {
                    long dialogId = Long.parseLong(line.substring(0, tab).trim());
                    String word = line.substring(tab + 1).trim();
                    if (dialogId != 0 && !word.isEmpty()) {
                        ArrayList<String> list = config.dialogKeywords.get(dialogId);
                        if (list == null) {
                            list = new ArrayList<>();
                            config.dialogKeywords.put(dialogId, list);
                        }
                        if (!list.contains(word)) {
                            list.add(word);
                        }
                    }
                } catch (NumberFormatException ignore) {
                }
            }
        }
        CACHE[account] = config;
        return config;
    }

    private static synchronized void save(int account, Config config) {
        String suffix = "_" + config.uid;
        StringBuilder users = new StringBuilder();
        for (Long id : config.blockedUsers) {
            if (users.length() > 0) {
                users.append(',');
            }
            users.append(id);
        }
        StringBuilder dialogWords = new StringBuilder();
        for (Map.Entry<Long, ArrayList<String>> entry : config.dialogKeywords.entrySet()) {
            for (String word : entry.getValue()) {
                if (dialogWords.length() > 0) {
                    dialogWords.append('\n');
                }
                dialogWords.append(entry.getKey()).append('\t').append(word);
            }
        }
        prefs().edit()
            .putBoolean("enabled" + suffix, config.enabled)
            .putBoolean("in_groups" + suffix, config.inGroups)
            .putBoolean("in_channels" + suffix, config.inChannels)
            .putString("keywords" + suffix, TextUtils.join("\n", config.keywords))
            .putString("blocked_users" + suffix, users.toString())
            .putString("dialog_keywords" + suffix, dialogWords.toString())
            .apply();
    }

    public static boolean isEnabled(int account) {
        return config(account).enabled;
    }

    public static synchronized void setEnabled(int account, boolean enabled) {
        Config config = config(account);
        config.enabled = enabled;
        save(account, config);
    }

    public static boolean isInGroups(int account) {
        return config(account).inGroups;
    }

    public static boolean isInChannels(int account) {
        return config(account).inChannels;
    }

    public static synchronized void setScope(int account, boolean inGroups, boolean inChannels) {
        Config config = config(account);
        config.inGroups = inGroups;
        config.inChannels = inChannels;
        save(account, config);
    }

    public static List<String> getKeywords(int account) {
        return new ArrayList<>(config(account).keywords);
    }

    public static synchronized void setKeywords(int account, Collection<String> words) {
        Config config = config(account);
        config.keywords.clear();
        if (words != null) {
            for (String word : words) {
                if (word == null) {
                    continue;
                }
                word = word.trim();
                if (!word.isEmpty() && !config.keywords.contains(word) && config.keywords.size() < MAX_KEYWORDS) {
                    config.keywords.add(word);
                }
            }
        }
        save(account, config);
    }

    public static List<Long> getBlockedUsers(int account) {
        return new ArrayList<>(config(account).blockedUsers);
    }

    public static synchronized void setBlockedUsers(int account, Collection<Long> ids) {
        Config config = config(account);
        config.blockedUsers.clear();
        if (ids != null) {
            for (Long id : ids) {
                if (id != null && id != 0) {
                    config.blockedUsers.add(id);
                }
            }
        }
        save(account, config);
    }

    /** 选词屏蔽入库前清洗：去首尾空白，换行/制表符压成空格（存储格式分隔符）。 */
    public static String sanitizeWord(String word) {
        if (word == null) {
            return "";
        }
        return word.replace('\n', ' ').replace('\r', ' ').replace('\t', ' ').trim();
    }

    /** 选词屏蔽「全部群组+全部频道」：并入全局词表，并确保总开关与两范围开启。返回实际新增数。 */
    public static synchronized int addGlobalKeywords(int account, Collection<String> words) {
        Config config = config(account);
        int added = 0;
        if (words != null) {
            for (String word : words) {
                word = sanitizeWord(word);
                if (!word.isEmpty() && !config.keywords.contains(word) && config.keywords.size() < MAX_KEYWORDS) {
                    config.keywords.add(word);
                    added++;
                }
            }
        }
        config.enabled = true;
        config.inGroups = true;
        config.inChannels = true;
        save(account, config);
        return added;
    }

    /** 选词屏蔽「当前会话」：写入该 dialog 专属词表，并确保总开关开启。返回实际新增数。 */
    public static synchronized int addDialogKeywords(int account, long dialogId, Collection<String> words) {
        Config config = config(account);
        ArrayList<String> list = config.dialogKeywords.get(dialogId);
        if (list == null) {
            list = new ArrayList<>();
            config.dialogKeywords.put(dialogId, list);
        }
        int added = 0;
        if (words != null) {
            for (String word : words) {
                word = sanitizeWord(word);
                if (!word.isEmpty() && !list.contains(word) && list.size() < MAX_KEYWORDS) {
                    list.add(word);
                    added++;
                }
            }
        }
        if (list.isEmpty()) {
            config.dialogKeywords.remove(dialogId);
        }
        config.enabled = true;
        save(account, config);
        return added;
    }

    /** 全部会话专属规则（dialog_id -> 词表副本），设置页汇总展示用。 */
    public static Map<Long, List<String>> getDialogKeywords(int account) {
        LinkedHashMap<Long, List<String>> result = new LinkedHashMap<>();
        for (Map.Entry<Long, ArrayList<String>> entry : config(account).dialogKeywords.entrySet()) {
            result.put(entry.getKey(), new ArrayList<>(entry.getValue()));
        }
        return result;
    }

    public static synchronized void removeDialogKeyword(int account, long dialogId, String word) {
        Config config = config(account);
        ArrayList<String> list = config.dialogKeywords.get(dialogId);
        if (list != null) {
            list.remove(word);
            if (list.isEmpty()) {
                config.dialogKeywords.remove(dialogId);
            }
            save(account, config);
        }
    }

    public static synchronized void clearDialogKeywords(int account, long dialogId) {
        Config config = config(account);
        if (config.dialogKeywords.remove(dialogId) != null) {
            save(account, config);
        }
    }

    public static synchronized void clearAllDialogKeywords(int account) {
        Config config = config(account);
        if (!config.dialogKeywords.isEmpty()) {
            config.dialogKeywords.clear();
            save(account, config);
        }
    }

    /**
     * 同步评估一条消息是否命中屏蔽。调用点在 adapter getItemViewType 与
     * 通知拼文本处，均为轻量判断：总开关关时直接返回，关键词只做子串包含。
     * dialog_id 从消息本身取（message.getDialogId()），聊天/通知/搜索三路径一致。
     */
    public static boolean isShielded(int account, MessageObject message) {
        if (message == null || message.messageOwner == null || message.isDateObject) {
            return false;
        }
        if (message.isOut()) {
            return false;
        }
        Config config = config(account);
        if (!config.enabled) {
            return false;
        }
        long dialogId = message.getDialogId();
        // 当前会话专属词：用户在该会话里主动选词添加，私聊也生效，不受群组/频道范围开关限制
        ArrayList<String> dialogWords = config.dialogKeywords.get(dialogId);
        if (dialogWords != null && !dialogWords.isEmpty()) {
            String text = extractText(message);
            if (!TextUtils.isEmpty(text)) {
                String lower = text.toLowerCase(Locale.ROOT);
                for (String word : dialogWords) {
                    if (lower.contains(word.toLowerCase(Locale.ROOT))) {
                        return true;
                    }
                }
            }
        }
        if (dialogId >= 0 || DialogObject.isEncryptedDialog(dialogId)) {
            return false;
        }
        long senderId = DialogObject.getPeerDialogId(message.messageOwner.from_id);
        if (senderId == 0) {
            senderId = dialogId;
        }
        if (senderId == config.uid) {
            return false;
        }
        if (config.blockedUsers.contains(senderId)) {
            return true;
        }
        if (config.keywords.isEmpty()) {
            return false;
        }
        boolean channel = ChatObject.isChannelAndNotMegaGroup(-dialogId, account);
        if (channel ? !config.inChannels : !config.inGroups) {
            return false;
        }
        String text = extractText(message);
        if (TextUtils.isEmpty(text)) {
            return false;
        }
        String lower = text.toLowerCase(Locale.ROOT);
        for (String word : config.keywords) {
            if (lower.contains(word.toLowerCase(Locale.ROOT))) {
                return true;
            }
        }
        return false;
    }

    /** 提取消息可屏蔽文本（正文+caption+语音转写+投票），选词面板展示全文也用它。 */
    public static String extractText(MessageObject message) {
        StringBuilder builder = new StringBuilder();
        TLRPC.Message owner = message.messageOwner;
        if (!TextUtils.isEmpty(owner.message)) {
            builder.append(owner.message);
        }
        if (!TextUtils.isEmpty(message.caption)) {
            if (builder.length() > 0) {
                builder.append('\n');
            }
            builder.append(message.caption);
        }
        if (!TextUtils.isEmpty(owner.voiceTranscription)) {
            if (builder.length() > 0) {
                builder.append('\n');
            }
            builder.append(owner.voiceTranscription);
        }
        if (owner.media instanceof TLRPC.TL_messageMediaPoll) {
            TLRPC.Poll poll = ((TLRPC.TL_messageMediaPoll) owner.media).poll;
            if (poll != null) {
                if (poll.question != null && !TextUtils.isEmpty(poll.question.text)) {
                    if (builder.length() > 0) {
                        builder.append('\n');
                    }
                    builder.append(poll.question.text);
                }
                if (poll.answers != null) {
                    for (TLRPC.PollAnswer answer : poll.answers) {
                        if (answer != null && answer.text != null && !TextUtils.isEmpty(answer.text.text)) {
                            builder.append('\n').append(answer.text.text);
                        }
                    }
                }
            }
        }
        return builder.toString();
    }
}
'''

# ======================================================================
# 新增类 2: KaertiShieldActivity —— 设置界面（org.telegram.ui）
# ======================================================================
KAERTI_SHIELD_ACTIVITY_JAVA = r'''package org.telegram.ui;

import static org.telegram.messenger.AndroidUtilities.dp;

import android.content.Context;
import android.text.TextUtils;
import android.util.TypedValue;
import android.view.ActionMode;
import android.view.Gravity;
import android.view.Menu;
import android.view.MenuItem;
import android.view.View;
import android.view.ViewGroup;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import android.widget.Toast;

import org.telegram.messenger.AndroidUtilities;
import org.telegram.messenger.DialogObject;
import org.telegram.messenger.KaertiShield;
import org.telegram.messenger.MessagesController;
import org.telegram.messenger.R;
import org.telegram.messenger.UserObject;
import org.telegram.tgnet.TLRPC;
import org.telegram.ui.ActionBar.ActionBar;
import org.telegram.ui.ActionBar.AlertDialog;
import org.telegram.ui.ActionBar.BaseFragment;
import org.telegram.ui.ActionBar.BottomSheet;
import org.telegram.ui.ActionBar.Theme;
import org.telegram.ui.Cells.HeaderCell;
import org.telegram.ui.Cells.RadioButtonCell;
import org.telegram.ui.Cells.ShadowSectionCell;
import org.telegram.ui.Cells.TextCheckCell;
import org.telegram.ui.Components.LayoutHelper;

import java.util.ArrayList;
import java.util.List;
import java.util.Map;

/**
 * [shield] 消息屏蔽设置 + 选词屏蔽面板。
 * 设置页：总开关、全局关键词（chip 可删）、生效范围、当前会话专属规则汇总、
 * 指定用户名单。规则只存本地并按账号隔离（见 KaertiShield）。
 * 选词面板照 Turrit 流程：长按消息「选词屏蔽」→ 拖选文字加 chip（最多 5）
 * → 提交选范围（全部群组+全部频道 / 当前会话）→ 写入规则并刷新聊天列表。
 */
public class KaertiShieldActivity extends BaseFragment {

    private LinearLayout keywordChipsContainer;
    private LinearLayout dialogRulesContainer;
    private LinearLayout blockedContainer;

    @Override
    protected boolean useSimpleActionBar() {
        return true;
    }

    // ==================================================================
    // 设置页
    // ==================================================================
    @Override
    public View createView(Context context) {
        setHasOwnBackground(true);
        simpleActionBar.setBackButtonImage(R.drawable.ic_ab_back);
        simpleActionBar.setTitle("消息屏蔽");
        simpleActionBar.setActionBarMenuOnItemClick(new ActionBar.ActionBarMenuOnItemClick() {
            @Override
            public void onItemClick(int id) {
                if (id == -1) {
                    finishFragment();
                }
            }
        });

        ScrollView scrollView = new ScrollView(context);
        scrollView.setBackgroundColor(Theme.getColor(Theme.key_windowBackgroundGray));
        LinearLayout root = new LinearLayout(context);
        root.setOrientation(LinearLayout.VERTICAL);
        scrollView.addView(root, new ScrollView.LayoutParams(
            ScrollView.LayoutParams.MATCH_PARENT, ScrollView.LayoutParams.WRAP_CONTENT));

        // ---- 总开关 ----
        LinearLayout section = section(context, root);
        TextCheckCell enabledCell = checkCell(context, "启用消息屏蔽", KaertiShield.isEnabled(currentAccount), false);
        enabledCell.setOnClickListener(v -> {
            boolean checked = !enabledCell.isChecked();
            enabledCell.setChecked(checked);
            KaertiShield.setEnabled(currentAccount, checked);
        });
        section.addView(enabledCell);
        section.addView(infoText(context,
            "命中规则的消息在聊天里隐藏、通知里遮罩、搜索里不出现；消息本身不删除，"
                + "未读数不变，关掉开关即可恢复显示。自己发的消息不屏蔽。长按消息选「选词屏蔽」可快速添加。"));
        root.addView(new ShadowSectionCell(context));

        // ---- 全局关键词 ----
        section = section(context, root);
        section.addView(header(context, "全局关键词"));
        TextCheckCell groupsCell = checkCell(context, "在群组中生效", KaertiShield.isInGroups(currentAccount), true);
        TextCheckCell channelsCell = checkCell(context, "在频道中生效", KaertiShield.isInChannels(currentAccount), false);
        groupsCell.setOnClickListener(v -> {
            groupsCell.setChecked(!groupsCell.isChecked());
            KaertiShield.setScope(currentAccount, groupsCell.isChecked(), channelsCell.isChecked());
        });
        channelsCell.setOnClickListener(v -> {
            channelsCell.setChecked(!channelsCell.isChecked());
            KaertiShield.setScope(currentAccount, groupsCell.isChecked(), channelsCell.isChecked());
        });
        section.addView(groupsCell);
        section.addView(channelsCell);
        keywordChipsContainer = new LinearLayout(context);
        keywordChipsContainer.setOrientation(LinearLayout.VERTICAL);
        keywordChipsContainer.setPadding(dp(21), dp(10), dp(21), dp(4));
        section.addView(keywordChipsContainer);
        refreshKeywordChips(context);
        section.addView(addWordRow(context, "输入关键词，包含即屏蔽（忽略大小写）", word -> {
            ArrayList<String> words = new ArrayList<>(KaertiShield.getKeywords(currentAccount));
            if (!words.contains(word)) {
                words.add(word);
                KaertiShield.setKeywords(currentAccount, words);
                refreshKeywordChips(context);
            }
        }));
        root.addView(new ShadowSectionCell(context));

        // ---- 当前会话专属规则 ----
        section = section(context, root);
        section.addView(header(context, "会话专属关键词"));
        section.addView(infoText(context, "在某个会话里选词屏蔽并选「当前会话」后，规则会出现在这里，只对该会话生效。"));
        dialogRulesContainer = new LinearLayout(context);
        dialogRulesContainer.setOrientation(LinearLayout.VERTICAL);
        section.addView(dialogRulesContainer);
        refreshDialogRules(context);
        root.addView(new ShadowSectionCell(context));

        // ---- 指定用户 ----
        section = section(context, root);
        section.addView(header(context, "指定用户屏蔽"));
        section.addView(infoText(context, "名单内用户在群组和频道里的发言将被隐藏。"));
        blockedContainer = new LinearLayout(context);
        blockedContainer.setOrientation(LinearLayout.VERTICAL);
        section.addView(blockedContainer);
        refreshBlockedList(context);
        TextView pickRow = actionRow(context, "从联系人选择");
        pickRow.setOnClickListener(v -> pickBlockedUsers(context));
        section.addView(pickRow);
        section.addView(addWordRow(context, "手动输入用户 id", text -> {
            try {
                long id = Long.parseLong(text);
                if (id == 0) {
                    throw new NumberFormatException();
                }
                ArrayList<Long> ids = new ArrayList<>(KaertiShield.getBlockedUsers(currentAccount));
                if (!ids.contains(id)) {
                    ids.add(id);
                    KaertiShield.setBlockedUsers(currentAccount, ids);
                    refreshBlockedList(context);
                }
            } catch (NumberFormatException e) {
                Toast.makeText(context, "id 格式不对", Toast.LENGTH_SHORT).show();
            }
        }));
        root.addView(new ShadowSectionCell(context));

        fragmentView = new FrameLayout(context);
        ((FrameLayout) fragmentView).addView(scrollView,
            LayoutHelper.createFrame(LayoutHelper.MATCH_PARENT, LayoutHelper.MATCH_PARENT));
        return fragmentView;
    }

    private LinearLayout section(Context context, LinearLayout root) {
        LinearLayout section = new LinearLayout(context);
        section.setOrientation(LinearLayout.VERTICAL);
        section.setBackgroundColor(Theme.getColor(Theme.key_windowBackgroundWhite));
        root.addView(section, LayoutHelper.createLinear(LayoutHelper.MATCH_PARENT, LayoutHelper.WRAP_CONTENT));
        return section;
    }

    private HeaderCell header(Context context, String text) {
        HeaderCell cell = new HeaderCell(context);
        cell.setText(text);
        return cell;
    }

    private TextCheckCell checkCell(Context context, String text, boolean checked, boolean divider) {
        TextCheckCell cell = new TextCheckCell(context);
        cell.setTextAndCheck(text, checked, divider);
        return cell;
    }

    private TextView infoText(Context context, String text) {
        TextView view = new TextView(context);
        view.setText(text);
        view.setTextColor(Theme.getColor(Theme.key_windowBackgroundWhiteGrayText));
        view.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 13);
        view.setPadding(dp(21), dp(6), dp(21), dp(12));
        return view;
    }

    private TextView actionRow(Context context, String text) {
        TextView view = new TextView(context);
        view.setText(text);
        view.setTextColor(Theme.getColor(Theme.key_windowBackgroundWhiteBlueText));
        view.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 16);
        view.setGravity(Gravity.CENTER_VERTICAL);
        view.setPadding(dp(21), 0, dp(21), 0);
        view.setLayoutParams(LayoutHelper.createLinear(LayoutHelper.MATCH_PARENT, 50));
        return view;
    }

    private interface WordConsumer {
        void accept(String word);
    }

    private LinearLayout addWordRow(Context context, String hint, WordConsumer consumer) {
        LinearLayout row = new LinearLayout(context);
        row.setOrientation(LinearLayout.HORIZONTAL);
        row.setGravity(Gravity.CENTER_VERTICAL);
        row.setPadding(dp(21), dp(4), dp(12), dp(10));
        EditText edit = new EditText(context);
        edit.setHint(hint);
        edit.setTextColor(Theme.getColor(Theme.key_windowBackgroundWhiteBlackText));
        edit.setHintTextColor(Theme.getColor(Theme.key_windowBackgroundWhiteGrayText));
        edit.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 15);
        edit.setSingleLine(true);
        edit.setBackground(null);
        row.addView(edit, LayoutHelper.createLinear(0, LayoutHelper.WRAP_CONTENT, 1f));
        TextView add = new TextView(context);
        add.setText("添加");
        add.setTextColor(Theme.getColor(Theme.key_windowBackgroundWhiteBlueText));
        add.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 15);
        add.setTypeface(AndroidUtilities.bold());
        add.setPadding(dp(12), dp(8), dp(9), dp(8));
        add.setOnClickListener(v -> {
            String word = KaertiShield.sanitizeWord(edit.getText().toString());
            if (!word.isEmpty()) {
                consumer.accept(word);
                edit.setText("");
            }
        });
        row.addView(add, LayoutHelper.createLinear(LayoutHelper.WRAP_CONTENT, LayoutHelper.WRAP_CONTENT));
        return row;
    }

    private void refreshKeywordChips(Context context) {
        if (keywordChipsContainer == null) {
            return;
        }
        keywordChipsContainer.removeAllViews();
        List<String> words = KaertiShield.getKeywords(currentAccount);
        if (words.isEmpty()) {
            TextView empty = new TextView(context);
            empty.setText("暂无全局关键词，长按消息选「选词屏蔽」或在下方手动添加");
            empty.setTextColor(Theme.getColor(Theme.key_windowBackgroundWhiteGrayText));
            empty.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 13);
            keywordChipsContainer.addView(empty);
            return;
        }
        ChipFlowLayout flow = new ChipFlowLayout(context);
        for (String word : words) {
            flow.addView(chip(context, word, () -> {
                ArrayList<String> newWords = new ArrayList<>(KaertiShield.getKeywords(currentAccount));
                newWords.remove(word);
                KaertiShield.setKeywords(currentAccount, newWords);
                refreshKeywordChips(context);
            }));
        }
        keywordChipsContainer.addView(flow, LayoutHelper.createLinear(LayoutHelper.MATCH_PARENT, LayoutHelper.WRAP_CONTENT));
    }

    private void refreshDialogRules(Context context) {
        if (dialogRulesContainer == null) {
            return;
        }
        dialogRulesContainer.removeAllViews();
        Map<Long, List<String>> rules = KaertiShield.getDialogKeywords(currentAccount);
        if (rules.isEmpty()) {
            dialogRulesContainer.addView(infoText(context, "暂无会话专属规则"));
            return;
        }
        for (Map.Entry<Long, List<String>> entry : rules.entrySet()) {
            final long dialogId = entry.getKey();
            LinearLayout titleRow = new LinearLayout(context);
            titleRow.setOrientation(LinearLayout.HORIZONTAL);
            titleRow.setGravity(Gravity.CENTER_VERTICAL);
            titleRow.setPadding(dp(21), dp(8), dp(12), 0);
            TextView title = new TextView(context);
            title.setText(dialogTitle(dialogId));
            title.setTextColor(Theme.getColor(Theme.key_windowBackgroundWhiteBlackText));
            title.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 15);
            title.setTypeface(AndroidUtilities.bold());
            title.setSingleLine(true);
            title.setEllipsize(TextUtils.TruncateAt.END);
            titleRow.addView(title, LayoutHelper.createLinear(0, LayoutHelper.WRAP_CONTENT, 1f));
            TextView clear = new TextView(context);
            clear.setText("清空");
            clear.setTextColor(Theme.getColor(Theme.key_text_RedRegular));
            clear.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 14);
            clear.setPadding(dp(12), dp(6), dp(9), dp(6));
            clear.setOnClickListener(v -> {
                KaertiShield.clearDialogKeywords(currentAccount, dialogId);
                refreshDialogRules(context);
            });
            titleRow.addView(clear, LayoutHelper.createLinear(LayoutHelper.WRAP_CONTENT, LayoutHelper.WRAP_CONTENT));
            dialogRulesContainer.addView(titleRow);
            ChipFlowLayout flow = new ChipFlowLayout(context);
            flow.setPadding(dp(21), dp(6), dp(21), dp(8));
            for (String word : entry.getValue()) {
                flow.addView(chip(context, word, () -> {
                    KaertiShield.removeDialogKeyword(currentAccount, dialogId, word);
                    refreshDialogRules(context);
                }));
            }
            dialogRulesContainer.addView(flow, LayoutHelper.createLinear(LayoutHelper.MATCH_PARENT, LayoutHelper.WRAP_CONTENT));
        }
        TextView clearAll = actionRow(context, "清空全部会话专属规则");
        clearAll.setTextColor(Theme.getColor(Theme.key_text_RedRegular));
        clearAll.setOnClickListener(v -> {
            KaertiShield.clearAllDialogKeywords(currentAccount);
            refreshDialogRules(context);
        });
        dialogRulesContainer.addView(clearAll);
    }

    private String dialogTitle(long dialogId) {
        MessagesController controller = MessagesController.getInstance(currentAccount);
        if (DialogObject.isUserDialog(dialogId)) {
            TLRPC.User user = controller.getUser(dialogId);
            return user != null ? UserObject.getUserName(user) : "用户 " + dialogId;
        }
        TLRPC.Chat chat = controller.getChat(-dialogId);
        return chat != null ? chat.title : "会话 " + dialogId;
    }

    private void pickBlockedUsers(Context context) {
        final List<Long> oldIds = KaertiShield.getBlockedUsers(currentAccount);
        UsersSelectActivity fragment = new UsersSelectActivity(true, new ArrayList<>(oldIds), 0).asPrivateChats();
        fragment.allowBots = true;
        fragment.doNotNewChats = true;
        fragment.setDelegate((ids, flags) -> {
            ArrayList<Long> result = new ArrayList<>();
            for (Long id : ids) {
                if (id != null && id > 0 && !result.contains(id)) {
                    result.add(id);
                }
            }
            // 选择器里查不到资料的用户（手动加的 id）保留，避免确认一次冲掉手动名单
            for (Long id : oldIds) {
                if (!result.contains(id) && MessagesController.getInstance(currentAccount).getUser(id) == null) {
                    result.add(id);
                }
            }
            KaertiShield.setBlockedUsers(currentAccount, result);
            refreshBlockedList(context);
        });
        presentFragment(fragment);
    }

    private void refreshBlockedList(Context context) {
        if (blockedContainer == null) {
            return;
        }
        blockedContainer.removeAllViews();
        List<Long> ids = KaertiShield.getBlockedUsers(currentAccount);
        if (ids.isEmpty()) {
            blockedContainer.addView(infoText(context, "名单为空"));
            return;
        }
        for (Long id : ids) {
            TLRPC.User user = MessagesController.getInstance(currentAccount).getUser(id);
            String name = user != null ? UserObject.getUserName(user) : "id " + id;
            LinearLayout row = new LinearLayout(context);
            row.setOrientation(LinearLayout.HORIZONTAL);
            row.setGravity(Gravity.CENTER_VERTICAL);
            row.setPadding(dp(21), dp(6), dp(12), dp(6));
            TextView avatar = new TextView(context);
            avatar.setText(name.isEmpty() ? "?" : name.substring(0, 1));
            avatar.setTextColor(Theme.getColor(Theme.key_featuredStickers_buttonText));
            avatar.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 16);
            avatar.setTypeface(AndroidUtilities.bold());
            avatar.setGravity(Gravity.CENTER);
            avatar.setBackground(Theme.createRoundRectDrawable(dp(21),
                Theme.getColor(Theme.key_featuredStickers_addButton)));
            row.addView(avatar, LayoutHelper.createLinear(42, 42));
            LinearLayout texts = new LinearLayout(context);
            texts.setOrientation(LinearLayout.VERTICAL);
            texts.setPadding(dp(14), 0, 0, 0);
            TextView nameView = new TextView(context);
            nameView.setText(name);
            nameView.setTextColor(Theme.getColor(Theme.key_windowBackgroundWhiteBlackText));
            nameView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 16);
            nameView.setSingleLine(true);
            nameView.setEllipsize(TextUtils.TruncateAt.END);
            texts.addView(nameView);
            TextView idView = new TextView(context);
            idView.setText("id " + id);
            idView.setTextColor(Theme.getColor(Theme.key_windowBackgroundWhiteGrayText));
            idView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 13);
            texts.addView(idView);
            row.addView(texts, LayoutHelper.createLinear(0, LayoutHelper.WRAP_CONTENT, 1f));
            TextView remove = new TextView(context);
            remove.setText("解除");
            remove.setTextColor(Theme.getColor(Theme.key_text_RedRegular));
            remove.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 15);
            remove.setPadding(dp(12), dp(8), dp(9), dp(8));
            final long removeId = id;
            remove.setOnClickListener(v -> {
                ArrayList<Long> newIds = new ArrayList<>(KaertiShield.getBlockedUsers(currentAccount));
                newIds.remove(Long.valueOf(removeId));
                KaertiShield.setBlockedUsers(currentAccount, newIds);
                refreshBlockedList(context);
            });
            row.addView(remove, LayoutHelper.createLinear(LayoutHelper.WRAP_CONTENT, LayoutHelper.WRAP_CONTENT));
            blockedContainer.addView(row, LayoutHelper.createLinear(LayoutHelper.MATCH_PARENT, LayoutHelper.WRAP_CONTENT));
        }
    }

    // ==================================================================
    // 选词屏蔽面板（长按消息菜单入口，照 Turrit 流程）
    // ==================================================================
    private static final int MAX_PICK_WORDS = 5;

    public static void showShieldWordPicker(BaseFragment fragment, int account, long dialogId,
                                            String text, Runnable onApplied) {
        Context context = fragment.getParentActivity();
        if (context == null || TextUtils.isEmpty(text)) {
            return;
        }
        Theme.ResourcesProvider resourcesProvider = fragment.getResourceProvider();
        final ArrayList<String> picked = new ArrayList<>();

        LinearLayout layout = new LinearLayout(context);
        layout.setOrientation(LinearLayout.VERTICAL);
        layout.setPadding(dp(16), dp(4), dp(16), dp(12));

        TextView subtitle = new TextView(context);
        subtitle.setText("按住开始选词");
        subtitle.setTextColor(Theme.getColor(Theme.key_dialogTextGray2, resourcesProvider));
        subtitle.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 14);
        layout.addView(subtitle);

        ScrollView textScroll = new ScrollView(context);
        TextView textView = new TextView(context);
        textView.setText(text);
        textView.setTextColor(Theme.getColor(Theme.key_dialogTextBlack, resourcesProvider));
        textView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 16);
        textView.setLineSpacing(dp(4), 1f);
        textView.setPadding(dp(12), dp(12), dp(12), dp(12));
        textView.setTextIsSelectable(true);
        textView.setHighlightColor(Theme.getColor(Theme.key_chat_inTextSelectionHighlight, resourcesProvider));
        textScroll.addView(textView, new ScrollView.LayoutParams(
            ScrollView.LayoutParams.MATCH_PARENT, ScrollView.LayoutParams.WRAP_CONTENT));
        textScroll.setBackground(Theme.createRoundRectDrawable(dp(12),
            Theme.multAlpha(Theme.getColor(Theme.key_dialogTextBlack, resourcesProvider), 0.06f)));
        layout.addView(textScroll, LayoutHelper.createLinear(LayoutHelper.MATCH_PARENT, 180, 0, 12, 0, 0));

        TextView countView = new TextView(context);
        countView.setTextColor(Theme.getColor(Theme.key_dialogTextGray2, resourcesProvider));
        countView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 14);
        layout.addView(countView, LayoutHelper.createLinear(LayoutHelper.MATCH_PARENT, LayoutHelper.WRAP_CONTENT, 0, 14, 0, 0));

        ChipFlowLayout chipsFlow = new ChipFlowLayout(context);
        layout.addView(chipsFlow, LayoutHelper.createLinear(LayoutHelper.MATCH_PARENT, LayoutHelper.WRAP_CONTENT, 0, 8, 0, 0));

        LinearLayout buttons = new LinearLayout(context);
        buttons.setOrientation(LinearLayout.HORIZONTAL);
        TextView addButton = pickerButton(context, resourcesProvider, "添加选中词", false);
        TextView submitButton = pickerButton(context, resourcesProvider, "提交", true);
        buttons.addView(addButton, LayoutHelper.createLinear(0, 48, 1f, 0, 0, 6, 0));
        buttons.addView(submitButton, LayoutHelper.createLinear(0, 48, 1f, 6, 0, 0, 0));
        layout.addView(buttons, LayoutHelper.createLinear(LayoutHelper.MATCH_PARENT, LayoutHelper.WRAP_CONTENT, 0, 14, 0, 0));

        final Runnable[] refresh = new Runnable[1];
        refresh[0] = () -> {
            countView.setText("已选关键词 (" + picked.size() + "/" + MAX_PICK_WORDS + ")");
            chipsFlow.removeAllViews();
            for (String word : picked) {
                chipsFlow.addView(chip(context, word, () -> {
                    picked.remove(word);
                    refresh[0].run();
                }));
            }
            submitButton.setAlpha(picked.isEmpty() ? 0.5f : 1f);
        };
        refresh[0].run();

        final Runnable addSelection = () -> {
            int start = Math.max(0, textView.getSelectionStart());
            int end = Math.max(0, textView.getSelectionEnd());
            if (start > end) {
                int tmp = start;
                start = end;
                end = tmp;
            }
            String word = start < end
                ? KaertiShield.sanitizeWord(textView.getText().subSequence(start, end).toString()) : "";
            if (word.isEmpty()) {
                Toast.makeText(context, "先按住拖选要屏蔽的文字", Toast.LENGTH_SHORT).show();
                return;
            }
            if (picked.contains(word)) {
                Toast.makeText(context, "已添加过这个词", Toast.LENGTH_SHORT).show();
                return;
            }
            if (picked.size() >= MAX_PICK_WORDS) {
                Toast.makeText(context, "最多选 " + MAX_PICK_WORDS + " 个关键词", Toast.LENGTH_SHORT).show();
                return;
            }
            picked.add(word);
            refresh[0].run();
        };
        addButton.setOnClickListener(v -> addSelection.run());
        textView.setCustomSelectionActionModeCallback(new ActionMode.Callback() {
            @Override
            public boolean onCreateActionMode(ActionMode mode, Menu menu) {
                menu.add(0, 1001, 0, "加入屏蔽词");
                return true;
            }

            @Override
            public boolean onPrepareActionMode(ActionMode mode, Menu menu) {
                return false;
            }

            @Override
            public boolean onActionItemClicked(ActionMode mode, MenuItem item) {
                if (item.getItemId() == 1001) {
                    addSelection.run();
                    mode.finish();
                    return true;
                }
                return false;
            }

            @Override
            public void onDestroyActionMode(ActionMode mode) {
            }
        });

        BottomSheet sheet = new BottomSheet.Builder(context, false, resourcesProvider)
            .setTitle("选词屏蔽", true)
            .setCustomView(layout)
            .create();
        submitButton.setOnClickListener(v -> {
            if (picked.isEmpty()) {
                Toast.makeText(context, "先选至少一个关键词", Toast.LENGTH_SHORT).show();
                return;
            }
            sheet.dismiss();
            showShieldScopeDialog(fragment, account, dialogId, new ArrayList<>(picked), onApplied);
        });
        fragment.showDialog(sheet);
    }

    private static TextView pickerButton(Context context, Theme.ResourcesProvider resourcesProvider,
                                         String text, boolean primary) {
        TextView button = new TextView(context);
        button.setText(text);
        button.setGravity(Gravity.CENTER);
        button.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 15);
        button.setTypeface(AndroidUtilities.bold());
        if (primary) {
            button.setTextColor(Theme.getColor(Theme.key_featuredStickers_buttonText, resourcesProvider));
            button.setBackground(Theme.createRoundRectDrawable(dp(24),
                Theme.getColor(Theme.key_featuredStickers_addButton, resourcesProvider)));
        } else {
            button.setTextColor(Theme.getColor(Theme.key_windowBackgroundWhiteBlueText, resourcesProvider));
            button.setBackground(Theme.createRoundRectDrawable(dp(24),
                Theme.multAlpha(Theme.getColor(Theme.key_windowBackgroundWhiteBlueText, resourcesProvider), 0.12f)));
        }
        return button;
    }

    private static void showShieldScopeDialog(BaseFragment fragment, int account, long dialogId,
                                              ArrayList<String> words, Runnable onApplied) {
        Context context = fragment.getParentActivity();
        if (context == null) {
            return;
        }
        LinearLayout layout = new LinearLayout(context);
        layout.setOrientation(LinearLayout.VERTICAL);
        TextView wordsView = new TextView(context);
        wordsView.setText(TextUtils.join("、", words));
        wordsView.setTextColor(Theme.getColor(Theme.key_dialogTextBlack, fragment.getResourceProvider()));
        wordsView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 15);
        wordsView.setPadding(dp(24), dp(4), dp(24), dp(8));
        layout.addView(wordsView);
        final int[] selected = {0};
        RadioButtonCell[] cells = new RadioButtonCell[2];
        cells[0] = new RadioButtonCell(context, true);
        cells[0].setTextAndValue("全部群组+全部频道", "所有群组和频道里包含选中内容的消息都被屏蔽", true, true);
        cells[1] = new RadioButtonCell(context, true);
        cells[1].setTextAndValue("当前会话", "只在当前会话里屏蔽包含选中内容的消息", false, false);
        for (int i = 0; i < cells.length; i++) {
            final int index = i;
            cells[i].setOnClickListener(v -> {
                selected[0] = index;
                for (int j = 0; j < cells.length; j++) {
                    cells[j].setChecked(j == index, true);
                }
            });
            layout.addView(cells[i], LayoutHelper.createLinear(LayoutHelper.MATCH_PARENT, LayoutHelper.WRAP_CONTENT));
        }
        fragment.showDialog(new AlertDialog.Builder(context, fragment.getResourceProvider())
            .setTitle("屏蔽关键词")
            .setView(layout)
            .setNegativeButton("取消", null)
            .setPositiveButton("屏蔽", (dialog, which) -> {
                if (selected[0] == 0) {
                    KaertiShield.addGlobalKeywords(account, words);
                    Toast.makeText(context, "包含选中内容的消息将在全部群组+全部频道被屏蔽", Toast.LENGTH_LONG).show();
                } else {
                    KaertiShield.addDialogKeywords(account, dialogId, words);
                    Toast.makeText(context, "包含选中内容的消息将在当前会话被屏蔽", Toast.LENGTH_LONG).show();
                }
                if (onApplied != null) {
                    onApplied.run();
                }
            })
            .create());
    }

    // ==================================================================
    // chip 与流式布局（照官方 chip 参数手写：高 28、圆角 14、13sp bold）
    // ==================================================================
    private static TextView chip(Context context, String word, Runnable onRemove) {
        TextView chip = new TextView(context);
        chip.setText(word + "  ×");
        chip.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 13);
        chip.setTypeface(AndroidUtilities.bold());
        chip.setIncludeFontPadding(false);
        chip.setGravity(Gravity.CENTER);
        chip.setSingleLine(true);
        chip.setEllipsize(TextUtils.TruncateAt.END);
        chip.setPadding(dp(11), 0, dp(11), 0);
        chip.setTextColor(Theme.getColor(Theme.key_windowBackgroundWhiteBlueText));
        chip.setBackground(Theme.createRoundRectDrawable(dp(14),
            Theme.multAlpha(Theme.getColor(Theme.key_windowBackgroundWhiteBlueText), 0.10f)));
        chip.setOnClickListener(v -> onRemove.run());
        return chip;
    }

    private static class ChipFlowLayout extends ViewGroup {
        ChipFlowLayout(Context context) {
            super(context);
        }

        @Override
        protected void onMeasure(int widthMeasureSpec, int heightMeasureSpec) {
            int available = MeasureSpec.getSize(widthMeasureSpec) - getPaddingLeft() - getPaddingRight();
            int x = 0;
            int y = 0;
            int lineHeight = dp(28);
            for (int i = 0; i < getChildCount(); i++) {
                View child = getChildAt(i);
                child.measure(MeasureSpec.makeMeasureSpec(available, MeasureSpec.AT_MOST),
                    MeasureSpec.makeMeasureSpec(dp(28), MeasureSpec.EXACTLY));
                int w = child.getMeasuredWidth();
                if (x > 0 && x + w > available) {
                    x = 0;
                    y += dp(34);
                }
                x += w + dp(5);
            }
            int height = getChildCount() == 0 ? 0 : y + lineHeight;
            setMeasuredDimension(MeasureSpec.getSize(widthMeasureSpec),
                height + getPaddingTop() + getPaddingBottom());
        }

        @Override
        protected void onLayout(boolean changed, int l, int t, int r, int b) {
            int available = r - l - getPaddingLeft() - getPaddingRight();
            int x = getPaddingLeft();
            int y = getPaddingTop();
            for (int i = 0; i < getChildCount(); i++) {
                View child = getChildAt(i);
                int w = child.getMeasuredWidth();
                if (x > getPaddingLeft() && x - getPaddingLeft() + w > available) {
                    x = getPaddingLeft();
                    y += dp(34);
                }
                child.layout(x, y, x + w, y + dp(28));
                x += w + dp(5);
            }
        }
    }
}
'''

write_new_file(os.path.join(JAVA, 'messenger/KaertiShield.java'), KAERTI_SHIELD_JAVA, 'KaertiShield.java')
write_new_file(os.path.join(JAVA, 'ui/KaertiShieldActivity.java'), KAERTI_SHIELD_ACTIVITY_JAVA, 'KaertiShieldActivity.java')

# ======================================================================
# ChatActivity: adapter 命中塌陷（import + viewType + 建行 + bind 早退）
# ======================================================================
path = os.path.join(JAVA, 'ui/ChatActivity.java')
s = read(path)
assert_absent(s, 'KaertiShield', 'ChatActivity')
s = replace_once(
    s,
    'import org.telegram.messenger.ImageLoader;\n',
    'import org.telegram.messenger.ImageLoader;\n'
    'import org.telegram.messenger.KaertiShield; // [shield]\n',
    'ChatActivity import')
s = replace_once(
    s,
    '                return messages.get(position - messagesStartRow).contentType;\n',
    '                final MessageObject kaertiShieldMessage = messages.get(position - messagesStartRow);\n'
    '                if (KaertiShield.isShielded(currentAccount, kaertiShieldMessage)) {\n'
    '                    return KaertiShield.VIEW_TYPE; // [shield] 命中消息塌陷隐藏\n'
    '                }\n'
    '                return kaertiShieldMessage.contentType;\n',
    'ChatActivity getItemViewType')
s = replace_once(
    s,
    '            } else if (viewType == 10) {\n',
    '            } else if (viewType == KaertiShield.VIEW_TYPE) { // [shield] 1px 空行\n'
    '                view = new View(mContext);\n'
    '                view.setMinimumHeight(1);\n'
    '            } else if (viewType == 10) {\n',
    'ChatActivity onCreateViewHolder')
s = replace_once(
    s,
    '        public void onBindViewHolder(RecyclerView.ViewHolder holder, int position) {\n'
    '            if (position == botInfoRow || position == botInfoEmptyRow) {\n',
    '        public void onBindViewHolder(RecyclerView.ViewHolder holder, int position) {\n'
    '            if (holder.getItemViewType() == KaertiShield.VIEW_TYPE) { // [shield] 塌陷行无需绑定\n'
    '                return;\n'
    '            }\n'
    '            if (position == botInfoRow || position == botInfoEmptyRow) {\n',
    'ChatActivity onBindViewHolder')
# 长按菜单「选词屏蔽」：常量（1001 避开上游编号段）
s = replace_once(
    s,
    '    public final static int OPTION_GIFT_ONCHAIN_OFFER_DECLINE = 119;\n',
    '    public final static int OPTION_GIFT_ONCHAIN_OFFER_DECLINE = 119;\n'
    '    public final static int OPTION_SHIELD_WORD_PICK = 1001; // [shield] 选词屏蔽\n',
    'ChatActivity OPTION_SHIELD_WORD_PICK')
# 菜单插入：fillMessageMenu 尾部按 OPTION_REPLY 下标插入，紧贴回复下方，一处覆盖全部分支。
# 条件：有正文/caption 可选、非自己、非广告/日期/action、非密聊、默认模式；
# 私聊也显示（可选「当前会话」范围），纯图片/贴纸无文本自动不显示。
s = replace_once(
    s,
    '        if (showWelcomeMessageRevertOption(primaryMessage)) {\n'
    '            items.add(getString(R.string.WelcomeMessageRevert));\n',
    '        final int kaertiShieldIndex = options.indexOf(OPTION_REPLY); // [shield] 选词屏蔽，紧贴回复下方\n'
    '        if (kaertiShieldIndex >= 0 && message != null && message.messageOwner != null\n'
    '                && message.messageOwner.action == null && !message.isDateObject\n'
    '                && !message.isOut() && !message.isSponsored()\n'
    '                && currentEncryptedChat == null && chatMode == MODE_DEFAULT\n'
    '                && (!TextUtils.isEmpty(message.messageOwner.message)\n'
    '                    || getMessageCaption(selectedObject, selectedObjectGroup) != null)) {\n'
    '            items.add(kaertiShieldIndex + 1, "选词屏蔽");\n'
    '            options.add(kaertiShieldIndex + 1, OPTION_SHIELD_WORD_PICK);\n'
    '            icons.add(kaertiShieldIndex + 1, R.drawable.msg_block2);\n'
    '        }\n'
    '        if (showWelcomeMessageRevertOption(primaryMessage)) {\n'
    '            items.add(getString(R.string.WelcomeMessageRevert));\n',
    'ChatActivity fillMessageMenu shield item')
# 点击分支：switch 尾部会清空 selectedObject，先捕获文本/dialog_id 再弹面板
s = replace_once(
    s,
    '            case OPTION_ADD_TO_STICKERS_OR_MASKS: {\n',
    '            case OPTION_SHIELD_WORD_PICK: { // [shield] 选词屏蔽\n'
    '                final String kaertiShieldText = KaertiShield.extractText(selectedObject);\n'
    '                final long kaertiShieldDialogId = dialog_id;\n'
    '                preserveDim = true;\n'
    '                KaertiShieldActivity.showShieldWordPicker(this, currentAccount, kaertiShieldDialogId,\n'
    '                    kaertiShieldText, () -> chatAdapter.notifyDataSetChanged(false));\n'
    '                break;\n'
    '            }\n'
    '            case OPTION_ADD_TO_STICKERS_OR_MASKS: {\n',
    'ChatActivity processSelectedOption shield')
write(path, s)
print('patched ChatActivity.java')

# ======================================================================
# NotificationsController: 两个拼通知文本入口命中遮罩
# （preview 置 false 同时挡住照片附件与语音数据挂载）
# ======================================================================
path = os.path.join(JAVA, 'messenger/NotificationsController.java')
s = read(path)
assert_absent(s, 'KaertiShield', 'NotificationsController')
s = replace_once(
    s,
    '    public String getShortStringForMessage(MessageObject messageObject, String[] userName, boolean[] preview) {\n'
    '        if (AndroidUtilities.needShowPasscode() || SharedConfig.isWaitingForPasscodeEnter) {\n'
    '            return LocaleController.getString(R.string.NotificationHiddenMessage);\n'
    '        }\n',
    '    public String getShortStringForMessage(MessageObject messageObject, String[] userName, boolean[] preview) {\n'
    '        if (AndroidUtilities.needShowPasscode() || SharedConfig.isWaitingForPasscodeEnter) {\n'
    '            return LocaleController.getString(R.string.NotificationHiddenMessage);\n'
    '        }\n'
    '        if (KaertiShield.isShielded(currentAccount, messageObject)) { // [shield] 通知文本遮罩\n'
    '            if (preview != null) {\n'
    '                preview[0] = false;\n'
    '            }\n'
    '            return KaertiShield.MASKED_TEXT;\n'
    '        }\n',
    'NotificationsController getShortStringForMessage')
s = replace_once(
    s,
    '    private String getStringForMessage(MessageObject messageObject, boolean shortMessage, boolean[] text, boolean[] preview) {\n'
    '        if (AndroidUtilities.needShowPasscode() || SharedConfig.isWaitingForPasscodeEnter) {\n'
    '            return LocaleController.getString(R.string.YouHaveNewMessage);\n'
    '        }\n',
    '    private String getStringForMessage(MessageObject messageObject, boolean shortMessage, boolean[] text, boolean[] preview) {\n'
    '        if (AndroidUtilities.needShowPasscode() || SharedConfig.isWaitingForPasscodeEnter) {\n'
    '            return LocaleController.getString(R.string.YouHaveNewMessage);\n'
    '        }\n'
    '        if (KaertiShield.isShielded(currentAccount, messageObject)) { // [shield] 通知文本遮罩\n'
    '            if (preview != null) {\n'
    '                preview[0] = false;\n'
    '            }\n'
    '            return KaertiShield.MASKED_TEXT;\n'
    '        }\n',
    'NotificationsController getStringForMessage')
write(path, s)
print('patched NotificationsController.java')

# ======================================================================
# MessagesSearchAdapter: 搜索结果数据层剔除命中消息
# ======================================================================
path = os.path.join(JAVA, 'ui/Adapters/MessagesSearchAdapter.java')
s = read(path)
assert_absent(s, 'KaertiShield', 'MessagesSearchAdapter')
s = replace_once(
    s,
    'import org.telegram.messenger.HashtagSearchController;\n',
    'import org.telegram.messenger.HashtagSearchController;\n'
    'import org.telegram.messenger.KaertiShield; // [shield]\n',
    'MessagesSearchAdapter import')
s = replace_once(
    s,
    '            if ((!m.hasValidGroupId() || m.isPrimaryGroupMessage) && !messageIds.contains(m.getId())) {\n',
    '            if ((!m.hasValidGroupId() || m.isPrimaryGroupMessage) && !messageIds.contains(m.getId()) && !KaertiShield.isShielded(currentAccount, m)) { // [shield] 搜索结果剔除命中消息\n',
    'MessagesSearchAdapter filter')
write(path, s)
print('patched MessagesSearchAdapter.java')

# ======================================================================
# SettingsActivity: 设置列表新增「消息屏蔽」入口（id 1001 避开上游编号段）
# ======================================================================
path = os.path.join(JAVA, 'ui/SettingsActivity.java')
s = read(path)
assert_absent(s, 'KaertiShield', 'SettingsActivity')
s = replace_once(
    s,
    '        items.add(SettingCell.Factory.of(10, IconBackgroundColors.PURPLE.top, IconBackgroundColors.PURPLE.bottom, R.drawable.settings_language, getString(R.string.SettingsLanguage), LocaleController.getCurrentLanguageName()));\n',
    '        items.add(SettingCell.Factory.of(10, IconBackgroundColors.PURPLE.top, IconBackgroundColors.PURPLE.bottom, R.drawable.settings_language, getString(R.string.SettingsLanguage), LocaleController.getCurrentLanguageName()));\n'
    '        items.add(SettingCell.Factory.of(1001, IconBackgroundColors.RED.top, IconBackgroundColors.RED.bottom, R.drawable.msg_block, "消息屏蔽", "关键词 / 指定用户")); // [shield]\n',
    'SettingsActivity item')
s = replace_once(
    s,
    '            case 10:\n'
    '                presentSettingFragment(new LanguageSelectActivity());\n'
    '                break;\n',
    '            case 10:\n'
    '                presentSettingFragment(new LanguageSelectActivity());\n'
    '                break;\n'
    '            case 1001: // [shield]\n'
    '                presentSettingFragment(new KaertiShieldActivity());\n'
    '                break;\n',
    'SettingsActivity onClick')
write(path, s)
print('patched SettingsActivity.java')
print('ALL PATCHES OK')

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
# - 做: 总开关、单套关键词表（子串包含、忽略大小写，范围可切群组/频道）、
#   指定用户屏蔽名单、聊天内命中消息塌陷隐藏（1px 空行）、通知文本遮罩、
#   规则只存本地 SharedPreferences 并按账号（clientUserId）隔离。
# - 不做: AI 广告过滤、多套方案、规则同步服务器、指定会话范围。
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
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Locale;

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
    }

    private static final Config[] CACHE = new Config[UserConfig.MAX_ACCOUNT_COUNT];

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
        prefs().edit()
            .putBoolean("enabled" + suffix, config.enabled)
            .putBoolean("in_groups" + suffix, config.inGroups)
            .putBoolean("in_channels" + suffix, config.inChannels)
            .putString("keywords" + suffix, TextUtils.join("\n", config.keywords))
            .putString("blocked_users" + suffix, users.toString())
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

    /**
     * 同步评估一条消息是否命中屏蔽。调用点在 adapter getItemViewType 与
     * 通知拼文本处，均为轻量判断：总开关关时直接返回，关键词只做子串包含。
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

    private static String extractText(MessageObject message) {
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
import android.view.Gravity;
import android.view.View;
import android.widget.Button;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.Switch;
import android.widget.TextView;
import android.widget.Toast;

import org.telegram.messenger.KaertiShield;
import org.telegram.messenger.MessagesController;
import org.telegram.messenger.R;
import org.telegram.messenger.UserObject;
import org.telegram.tgnet.TLRPC;
import org.telegram.ui.ActionBar.ActionBar;
import org.telegram.ui.ActionBar.BaseFragment;
import org.telegram.ui.ActionBar.Theme;
import org.telegram.ui.Components.LayoutHelper;

import java.util.ArrayList;
import java.util.List;

/**
 * [shield] 消息屏蔽设置：总开关、关键词表与生效范围、指定用户名单。
 * 规则只存本地并按账号隔离（见 KaertiShield）。
 */
public class KaertiShieldActivity extends BaseFragment {

    private LinearLayout blockedContainer;

    @Override
    protected boolean useSimpleActionBar() {
        return true;
    }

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

        final int textColor = Theme.getColor(Theme.key_windowBackgroundWhiteBlackText);
        final int grayColor = Theme.getColor(Theme.key_windowBackgroundWhiteGrayText);

        ScrollView scrollView = new ScrollView(context);
        scrollView.setBackgroundColor(Theme.getColor(Theme.key_windowBackgroundWhite));
        LinearLayout root = new LinearLayout(context);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setPadding(dp(16), dp(12), dp(16), dp(24));
        scrollView.addView(root, new ScrollView.LayoutParams(
            ScrollView.LayoutParams.MATCH_PARENT, ScrollView.LayoutParams.WRAP_CONTENT));

        Switch enabledSwitch = new Switch(context);
        enabledSwitch.setText("启用消息屏蔽");
        enabledSwitch.setTextColor(textColor);
        enabledSwitch.setTextSize(16);
        enabledSwitch.setChecked(KaertiShield.isEnabled(currentAccount));
        enabledSwitch.setOnCheckedChangeListener((buttonView, isChecked) ->
            KaertiShield.setEnabled(currentAccount, isChecked));
        root.addView(enabledSwitch, LayoutHelper.createLinear(LayoutHelper.MATCH_PARENT, LayoutHelper.WRAP_CONTENT));

        root.addView(infoText(context,
            "命中规则的消息在聊天里隐藏、通知里遮罩、搜索里不出现；消息本身不删除，"
                + "未读数不变，关掉开关即可恢复显示。只对群组和频道生效，自己发的消息不屏蔽。",
            grayColor));

        root.addView(headerText(context, "关键词屏蔽", textColor));
        Switch groupsSwitch = new Switch(context);
        groupsSwitch.setText("在群组中生效");
        groupsSwitch.setTextColor(textColor);
        groupsSwitch.setChecked(KaertiShield.isInGroups(currentAccount));
        root.addView(groupsSwitch, LayoutHelper.createLinear(LayoutHelper.MATCH_PARENT, LayoutHelper.WRAP_CONTENT));
        Switch channelsSwitch = new Switch(context);
        channelsSwitch.setText("在频道中生效");
        channelsSwitch.setTextColor(textColor);
        channelsSwitch.setChecked(KaertiShield.isInChannels(currentAccount));
        root.addView(channelsSwitch, LayoutHelper.createLinear(LayoutHelper.MATCH_PARENT, LayoutHelper.WRAP_CONTENT));
        android.widget.CompoundButton.OnCheckedChangeListener scopeListener = (buttonView, isChecked) ->
            KaertiShield.setScope(currentAccount, groupsSwitch.isChecked(), channelsSwitch.isChecked());
        groupsSwitch.setOnCheckedChangeListener(scopeListener);
        channelsSwitch.setOnCheckedChangeListener(scopeListener);

        EditText keywordsEdit = new EditText(context);
        keywordsEdit.setHint("每行一个关键词，包含即屏蔽（忽略大小写）");
        keywordsEdit.setTextColor(textColor);
        keywordsEdit.setHintTextColor(grayColor);
        keywordsEdit.setMinLines(4);
        keywordsEdit.setGravity(Gravity.TOP);
        keywordsEdit.setText(TextUtils.join("\n", KaertiShield.getKeywords(currentAccount)));
        root.addView(keywordsEdit, LayoutHelper.createLinear(LayoutHelper.MATCH_PARENT, LayoutHelper.WRAP_CONTENT, 0, 8, 0, 0));

        Button saveKeywordsButton = new Button(context);
        saveKeywordsButton.setText("保存关键词");
        saveKeywordsButton.setOnClickListener(v -> {
            ArrayList<String> words = new ArrayList<>();
            for (String line : keywordsEdit.getText().toString().split("\n")) {
                if (!line.trim().isEmpty()) {
                    words.add(line.trim());
                }
            }
            KaertiShield.setKeywords(currentAccount, words);
            keywordsEdit.setText(TextUtils.join("\n", KaertiShield.getKeywords(currentAccount)));
            Toast.makeText(context, "已保存 " + KaertiShield.getKeywords(currentAccount).size() + " 个关键词", Toast.LENGTH_SHORT).show();
        });
        root.addView(saveKeywordsButton, LayoutHelper.createLinear(LayoutHelper.MATCH_PARENT, LayoutHelper.WRAP_CONTENT, 0, 8, 0, 0));

        root.addView(headerText(context, "指定用户屏蔽", textColor));
        root.addView(infoText(context, "名单内用户在群组和频道里的发言将被隐藏。", grayColor));
        blockedContainer = new LinearLayout(context);
        blockedContainer.setOrientation(LinearLayout.VERTICAL);
        root.addView(blockedContainer, LayoutHelper.createLinear(LayoutHelper.MATCH_PARENT, LayoutHelper.WRAP_CONTENT));
        refreshBlockedList(context, textColor, grayColor);

        Button pickButton = new Button(context);
        pickButton.setText("从联系人选择");
        pickButton.setOnClickListener(v -> {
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
                // 选择器里查不到资料的用户（手动加的 id）不会出现在结果里，保留它们，
                // 避免打开选择器确认一次就把手动名单冲掉；这类 id 在下方列表里删。
                for (Long id : oldIds) {
                    if (!result.contains(id) && MessagesController.getInstance(currentAccount).getUser(id) == null) {
                        result.add(id);
                    }
                }
                KaertiShield.setBlockedUsers(currentAccount, result);
                refreshBlockedList(context, textColor, grayColor);
            });
            presentFragment(fragment);
        });
        root.addView(pickButton, LayoutHelper.createLinear(LayoutHelper.MATCH_PARENT, LayoutHelper.WRAP_CONTENT, 0, 8, 0, 0));

        LinearLayout manualRow = new LinearLayout(context);
        manualRow.setOrientation(LinearLayout.HORIZONTAL);
        EditText idEdit = new EditText(context);
        idEdit.setHint("手动输入用户 id");
        idEdit.setTextColor(textColor);
        idEdit.setHintTextColor(grayColor);
        idEdit.setSingleLine(true);
        manualRow.addView(idEdit, LayoutHelper.createLinear(0, LayoutHelper.WRAP_CONTENT, 1f));
        Button addButton = new Button(context);
        addButton.setText("添加");
        addButton.setOnClickListener(v -> {
            try {
                long id = Long.parseLong(idEdit.getText().toString().trim());
                if (id == 0) {
                    throw new NumberFormatException();
                }
                ArrayList<Long> ids = new ArrayList<>(KaertiShield.getBlockedUsers(currentAccount));
                if (!ids.contains(id)) {
                    ids.add(id);
                    KaertiShield.setBlockedUsers(currentAccount, ids);
                    refreshBlockedList(context, textColor, grayColor);
                }
                idEdit.setText("");
            } catch (NumberFormatException e) {
                Toast.makeText(context, "id 格式不对", Toast.LENGTH_SHORT).show();
            }
        });
        manualRow.addView(addButton, LayoutHelper.createLinear(LayoutHelper.WRAP_CONTENT, LayoutHelper.WRAP_CONTENT));
        root.addView(manualRow, LayoutHelper.createLinear(LayoutHelper.MATCH_PARENT, LayoutHelper.WRAP_CONTENT, 0, 8, 0, 0));

        fragmentView = new FrameLayout(context);
        ((FrameLayout) fragmentView).addView(scrollView,
            LayoutHelper.createFrame(LayoutHelper.MATCH_PARENT, LayoutHelper.MATCH_PARENT));
        return fragmentView;
    }

    private TextView headerText(Context context, String text, int color) {
        TextView view = new TextView(context);
        view.setText(text);
        view.setTextColor(color);
        view.setTextSize(16);
        view.setPadding(0, dp(20), 0, dp(8));
        return view;
    }

    private TextView infoText(Context context, String text, int color) {
        TextView view = new TextView(context);
        view.setText(text);
        view.setTextColor(color);
        view.setTextSize(13);
        view.setPadding(0, dp(6), 0, dp(6));
        return view;
    }

    private void refreshBlockedList(Context context, int textColor, int grayColor) {
        if (blockedContainer == null) {
            return;
        }
        blockedContainer.removeAllViews();
        List<Long> ids = KaertiShield.getBlockedUsers(currentAccount);
        if (ids.isEmpty()) {
            blockedContainer.addView(infoText(context, "名单为空", grayColor));
            return;
        }
        for (Long id : ids) {
            LinearLayout row = new LinearLayout(context);
            row.setOrientation(LinearLayout.HORIZONTAL);
            row.setGravity(Gravity.CENTER_VERTICAL);
            TLRPC.User user = MessagesController.getInstance(currentAccount).getUser(id);
            TextView nameView = new TextView(context);
            nameView.setText(user != null ? UserObject.getUserName(user) + " (" + id + ")" : "id " + id);
            nameView.setTextColor(textColor);
            nameView.setTextSize(15);
            row.addView(nameView, LayoutHelper.createLinear(0, LayoutHelper.WRAP_CONTENT, 1f));
            Button removeButton = new Button(context);
            removeButton.setText("解除");
            final long removeId = id;
            removeButton.setOnClickListener(v -> {
                ArrayList<Long> newIds = new ArrayList<>(KaertiShield.getBlockedUsers(currentAccount));
                newIds.remove(Long.valueOf(removeId));
                KaertiShield.setBlockedUsers(currentAccount, newIds);
                refreshBlockedList(context, textColor, grayColor);
            });
            row.addView(removeButton, LayoutHelper.createLinear(LayoutHelper.WRAP_CONTENT, LayoutHelper.WRAP_CONTENT));
            blockedContainer.addView(row, LayoutHelper.createLinear(LayoutHelper.MATCH_PARENT, LayoutHelper.WRAP_CONTENT));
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

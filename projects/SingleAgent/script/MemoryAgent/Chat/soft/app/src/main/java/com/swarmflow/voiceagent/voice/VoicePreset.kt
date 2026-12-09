package com.swarmflow.voiceagent.voice

/**
 * 历史音色预设（aishell3 时代的 5 个说话人编号）。
 *
 * v0.4 起播报模型换成 MeloTTS（单说话人），这五个选项不再生效：
 * 设置里存的旧下标仍然能读出来（[of] 不会抛异常），只是引擎会忽略它。
 * 保留枚举而不是删掉，是为了旧版本的设置文件不报错，也方便以后换回多说话人模型。
 *
 * aishell3 一共建了 174 个说话人，但音高分布并不均匀：大多挤在 220 Hz 附近，
 * 直接"挑差异最大"会选出一堆只差十几 Hz、听感撞脸的组合。这里用的是实测数据——
 * 让 174 个人用同一句话、同一模型各念一遍（[VitsTts.dumpVoices]），
 * 再按 F0 中位数排序、对数等距取 5 个，任意相邻两个都差 3.8 个半音以上，
 * 同时避开频谱质心过低（发闷、像被棉被捂着）的候选。
 *
 * sid 与实测音高的对应可重跑 `tools/pick_voices.py` 复现，改 sid 前先看一眼那里。
 */
enum class VoicePreset(
    /** 模型内部的说话人编号，运行时传给 generate(text, sid, speed)。 */
    val sid: Int,
    /** 设置页里的按钮文字，两个字便于排成一行。 */
    val label: String,
    /** 选中后显示的一句人话说明。 */
    val hint: String,
) {
    DEEP(74, "低沉", "音高最低，男声感明显，适合念长段说明"),
    WARM(40, "浑厚", "偏低音，语气稳，念得清楚"),
    MELLOW(102, "温和", "中音，最没有攻击性的一种"),
    ANCHOR(104, "播报", "默认。语速利落、音色明亮，最接近电台播报"),
    BRIGHT(42, "清亮", "音高最高，清脆，短句应答最精神");

    companion object {
        /** 默认播报员音色。 */
        val DEFAULT = ANCHOR

        /** 越界不抛异常：设置文件损坏或旧版本留下来的值时退化成默认。 */
        fun of(index: Int): VoicePreset = entries[index.coerceIn(0, entries.size - 1)]
    }
}

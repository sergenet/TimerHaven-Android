package com.sergenet.TimerHavenApp

import android.content.Context
import android.content.Intent
import android.net.Uri
import androidx.annotation.DrawableRes
import androidx.annotation.StringRes

/**
 * Every tool the app ships, so shortcuts can point straight at one page instead of the menu.
 * Pages live in assets/ and are listed in assets/index.html.
 *
 * Names are resource ids, not literals: the page's language picker decides what the app speaks,
 * so the pin dialog and the home-screen icon have to be looked up through NativeLocale rather
 * than frozen as English at build time.
 */
data class Tool(
    val id: String,
    @StringRes val titleRes: Int,
    @StringRes val shortRes: Int,
    val page: String,
    @DrawableRes val icon: Int
)

/** The tool's full name in the language the page is showing. */
fun Tool.title(context: Context): String = NativeLocale.string(context, titleRes)

/** The short name, sized to sit under a home-screen icon. */
fun Tool.shortLabel(context: Context): String = NativeLocale.string(context, shortRes)

object ToolCatalog {

    /** Deep link scheme used by shortcuts: timerhaven://tool/<id> */
    const val SCHEME = "timerhaven"
    const val HOST = "tool"
    const val HOME_PAGE = "index.html"

    val tools: List<Tool> = listOf(
        Tool("alarm", R.string.tool_alarm_title, R.string.tool_alarm_short, "alarm.html", R.drawable.ic_tool_countdown),
        Tool("pomodoro", R.string.tool_pomodoro_title, R.string.tool_pomodoro_short, "pomodoro-en.html", R.drawable.ic_tool_pomodoro),
        Tool("countdown", R.string.tool_countdown_title, R.string.tool_countdown_short, "countdown-en.html", R.drawable.ic_tool_countdown),
        Tool("stopwatch", R.string.tool_stopwatch_title, R.string.tool_stopwatch_short, "stopwatch-en.html", R.drawable.ic_tool_stopwatch),
        Tool("tasktimer", R.string.tool_task_title, R.string.tool_task_short, "timer-en.html", R.drawable.ic_tool_tasktimer),
        Tool("calendar", R.string.tool_calendar_title, R.string.tool_calendar_short, "calendar-en.html", R.drawable.ic_tool_calendar),
        Tool("habits", R.string.tool_habit_title, R.string.tool_habit_short, "habit-tracker-en.html", R.drawable.ic_tool_habits),
        Tool("meeting", R.string.tool_meeting_title, R.string.tool_meeting_short, "meeting-planner-en.html", R.drawable.ic_tool_meeting),
        Tool("clipboard", R.string.tool_clipboard_title, R.string.tool_clipboard_short, "clipboard-manager-en.html", R.drawable.ic_tool_clipboard),
        Tool("focusmusic", R.string.tool_focus_title, R.string.tool_focus_short, "focus-music-en.html", R.drawable.ic_tool_music),
        Tool("notes", R.string.tool_notes_title, R.string.tool_notes_short, "notes-en.html", R.drawable.ic_tool_notes),
        Tool("currency", R.string.tool_currency_title, R.string.tool_currency_short, "currency-en.html", R.drawable.ic_tool_currency),
        Tool("passwords", R.string.tool_password_title, R.string.tool_password_short, "password-generator-en.html", R.drawable.ic_tool_password),
        Tool("units", R.string.tool_unit_title, R.string.tool_unit_short, "unit-converter-en.html", R.drawable.ic_tool_units),
        Tool("weather", R.string.tool_weather_title, R.string.tool_weather_short, "weather-en.html", R.drawable.ic_tool_weather),
        Tool("worldclock", R.string.tool_world_title, R.string.tool_world_short, "world-clock-en.html", R.drawable.ic_tool_worldclock)
    )

    fun homeUrl(): String = "file:///android_asset/$HOME_PAGE"

    fun assetUrl(tool: Tool): String = "file:///android_asset/${tool.page}"

    fun uriFor(id: String): Uri = Uri.parse("$SCHEME://$HOST/$id")

    fun byId(id: String?): Tool? = tools.firstOrNull { it.id == id }

    /** Matches a currently loaded page (asset URL) back to its tool. */
    fun byUrl(url: String?): Tool? {
        val page = url?.substringAfterLast('/')?.substringBefore('?')?.substringBefore('#') ?: return null
        return tools.firstOrNull { it.page.equals(page, ignoreCase = true) }
    }

    /**
     * Turns a shortcut's timerhaven://tool/<id> intent into the asset URL to load.
     * Returns null when the intent carries no tool deep link.
     */
    fun resolveLaunchUrl(intent: Intent?): String? {
        val data = intent?.data ?: return null
        if (!SCHEME.equals(data.scheme, ignoreCase = true)) return null
        if (!HOST.equals(data.host, ignoreCase = true)) return null
        val id = data.pathSegments?.firstOrNull() ?: return null
        return byId(id)?.let { assetUrl(it) }
    }
}

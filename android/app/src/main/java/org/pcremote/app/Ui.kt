@file:OptIn(ExperimentalMaterial3Api::class)

package org.pcremote.app

import android.os.Build
import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.PickVisualMediaRequest
import androidx.activity.result.contract.ActivityResultContracts
import androidx.annotation.DrawableRes
import androidx.annotation.StringRes
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.GridItemSpan
import androidx.compose.foundation.lazy.grid.LazyGridItemScope
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.toggleable
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.systemGestureExclusion
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.hapticfeedback.HapticFeedbackType
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.input.pointer.positionChange
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalHapticFeedback
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.res.pluralStringResource
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.onClick
import androidx.compose.ui.semantics.role
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.repeatOnLifecycle
import coil.ImageLoader
import coil.compose.AsyncImage
import coil.compose.SubcomposeAsyncImage

@Composable
fun AppTheme(content: @Composable () -> Unit) {
    val dark = isSystemInDarkTheme()
    val context = LocalContext.current
    val colors = when {
        Build.VERSION.SDK_INT >= 31 -> if (dark) dynamicDarkColorScheme(context) else dynamicLightColorScheme(context)
        dark -> darkColorScheme(primary = Color(0xFF9CCAFF))
        else -> lightColorScheme(primary = Color(0xFF1F5F9E))
    }
    MaterialTheme(colorScheme = colors, content = content)
}

@Composable
private fun Icon(@DrawableRes icon: Int, @StringRes label: Int? = null, modifier: Modifier = Modifier) {
    Icon(painterResource(icon), label?.let { stringResource(it) }, modifier)
}

/** Runs block while the app is on screen. */
@Composable
private fun WhileVisible(vararg keys: Any?, block: suspend () -> Unit) {
    val lifecycle = LocalLifecycleOwner.current.lifecycle
    LaunchedEffect(lifecycle, *keys) { lifecycle.repeatOnLifecycle(Lifecycle.State.STARTED) { block() } }
}

@Composable
fun App(model: AppViewModel) {
    val snackbar = remember { SnackbarHostState() }
    model.message?.let { message ->
        val text = message.argument?.let { stringResource(message.text, it) } ?: stringResource(message.text)
        LaunchedEffect(message) {
            snackbar.showSnackbar(text)
            model.message = null
        }
    }
    val screen = model.screen
    BackHandler(screen != Screen.Home) { model.back() }
    WhileVisible { model.discover() }
    when (screen) {
        Screen.Home -> HomeScreen(model, snackbar)
        Screen.Add -> AddScreen(model, snackbar)
        is Screen.Pair -> PairScreen(model, screen, snackbar)
        is Screen.Details -> model.find(screen.fingerprint)?.let { DetailsScreen(model, it, snackbar) }
        is Screen.Rename -> model.find(screen.fingerprint)?.let { RenameScreen(model, it, snackbar) }
        is Screen.Keyboard -> model.find(screen.fingerprint)?.let { KeyboardScreen(model, it, snackbar) }
        is Screen.Mouse -> model.find(screen.fingerprint)?.let { MouseScreen(model, it, snackbar) }
        is Screen.Background -> model.find(screen.fingerprint)?.let { BackgroundScreen(model, it, snackbar) }
    }
}

@Composable
private fun Page(
    title: String,
    snackbar: SnackbarHostState,
    onBack: (() -> Unit)? = null,
    actions: @Composable RowScope.() -> Unit = {},
    button: @Composable () -> Unit = {},
    scrolls: Boolean = true,
    content: @Composable ColumnScope.() -> Unit,
) {
    Scaffold(
        topBar = {
            TopAppBar(
                title = { Text(title, maxLines = 1, overflow = TextOverflow.Ellipsis) },
                navigationIcon = { if (onBack != null) IconButton(onBack) { Icon(R.drawable.ic_back, R.string.back) } },
                actions = actions,
            )
        },
        floatingActionButton = button,
        snackbarHost = { SnackbarHost(snackbar) },
    ) { padding ->
        Column(
            Modifier.padding(padding).imePadding().fillMaxSize()
                .then(if (scrolls) Modifier.verticalScroll(rememberScrollState()) else Modifier).padding(16.dp),
            verticalArrangement = Arrangement.spacedBy(16.dp),
            content = content,
        )
    }
}

// Home

@Composable
private fun HomeScreen(model: AppViewModel, snackbar: SnackbarHostState) {
    WhileVisible { model.poll(null) }
    Page(
        stringResource(R.string.computers), snackbar,
        button = {
            // The variant with separate icon and text hides the text from screen readers
            ExtendedFloatingActionButton({ model.show(Screen.Add) }) {
                Icon(R.drawable.ic_add)
                Spacer(Modifier.width(12.dp))
                Text(stringResource(R.string.add_computer))
            }
        },
    ) {
        if (model.computers.isEmpty()) Text(stringResource(R.string.connect_help))
        for (computer in model.computers) {
            val status = model.statuses[computer.fingerprint] ?: Status.Loading
            Card({ model.show(Screen.Details(computer.fingerprint)) }, Modifier.fillMaxWidth()) {
                Row(
                    Modifier.padding(16.dp), Arrangement.spacedBy(16.dp), Alignment.CenterVertically,
                ) {
                    Icon(R.drawable.ic_computer)
                    Column(Modifier.weight(1f)) {
                        Text(computer.label, style = MaterialTheme.typography.titleMedium)
                        Text(stringResource(statusText(status)), style = MaterialTheme.typography.bodySmall)
                    }
                    val color = if (status is Status.Online) Color(0xFF43A047) else MaterialTheme.colorScheme.outline
                    Box(Modifier.size(12.dp).background(color, CircleShape))
                }
            }
        }
        Spacer(Modifier.height(72.dp)) // room for the button
    }
}

@StringRes
private fun statusText(status: Status) = when (status) {
    Status.Loading -> R.string.connecting
    Status.Offline -> R.string.offline
    Status.NotReady -> R.string.not_ready
    Status.Unpaired -> R.string.unpaired
    is Status.Online -> R.string.online
}

// Adding a computer

@Composable
private fun AddScreen(model: AppViewModel, snackbar: SnackbarHostState) {
    var address by rememberSaveable { mutableStateOf("") }
    Page(stringResource(R.string.add_computer), snackbar, model::back) {
        Text(stringResource(R.string.connect_help))
        for (host in model.discovered) {
            Card({ model.pair(host) }, Modifier.fillMaxWidth()) {
                Row(Modifier.padding(16.dp), Arrangement.spacedBy(16.dp), Alignment.CenterVertically) {
                    Icon(R.drawable.ic_computer)
                    Column {
                        Text(host.name, style = MaterialTheme.typography.titleMedium)
                        Text("${host.address}:${host.port}", style = MaterialTheme.typography.bodySmall)
                        host.fingerprint?.let(model::find)?.let {
                            Text(stringResource(R.string.already_paired, it.label), style = MaterialTheme.typography.bodySmall)
                        }
                    }
                }
            }
        }
        if (model.discovered.isEmpty()) {
            Row(horizontalArrangement = Arrangement.spacedBy(12.dp), verticalAlignment = Alignment.CenterVertically) {
                CircularProgressIndicator(Modifier.size(20.dp), strokeWidth = 2.dp)
                Text(stringResource(R.string.searching))
            }
        }
        HorizontalDivider()
        OutlinedTextField(
            address, { address = it }, Modifier.fillMaxWidth(),
            label = { Text(stringResource(R.string.manual_address)) },
            placeholder = { Text(stringResource(R.string.manual_hint)) },
            singleLine = true,
            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri, imeAction = ImeAction.Go),
            keyboardActions = KeyboardActions(onGo = { model.pair(address) }),
        )
        Button({ model.pair(address) }, enabled = address.isNotBlank()) { Text(stringResource(R.string.go_on)) }
    }
}

@Composable
private fun PairScreen(model: AppViewModel, screen: Screen.Pair, snackbar: SnackbarHostState) {
    Page(screen.host.name, snackbar, model::back) {
        if (screen.code == null) {
            Text(stringResource(R.string.connecting))
        } else {
            Text(stringResource(R.string.compare_code, screen.host.name))
            Text(
                screen.code.take(3) + " " + screen.code.drop(3),
                style = MaterialTheme.typography.displayMedium,
                fontFamily = FontFamily.Monospace,
                fontWeight = FontWeight.Bold,
            )
            Text(stringResource(R.string.compare_warning), style = MaterialTheme.typography.bodySmall)
        }
        LinearProgressIndicator(Modifier.fillMaxWidth())
    }
}

@Composable
private fun RenameScreen(model: AppViewModel, computer: Computer, snackbar: SnackbarHostState) {
    var label by rememberSaveable { mutableStateOf(computer.label) }
    val duplicate = model.computers.any {
        it.fingerprint != computer.fingerprint && it.label.equals(label.trim(), ignoreCase = true)
    }
    Page(stringResource(R.string.computer_name), snackbar, model::back) {
        Text(stringResource(R.string.rename_help, computer.name, "${computer.address}:${computer.port}"))
        OutlinedTextField(
            label, { label = it.take(40) }, Modifier.fillMaxWidth(),
            label = { Text(stringResource(R.string.computer_name)) },
            supportingText = if (duplicate) { { Text(stringResource(R.string.duplicate_name)) } } else null,
            isError = duplicate,
            singleLine = true,
            keyboardOptions = KeyboardOptions(imeAction = ImeAction.Done),
            keyboardActions = KeyboardActions(onDone = { model.rename(computer, label) }),
        )
        Button({ model.rename(computer, label) }) { Text(stringResource(R.string.save)) }
    }
}

// Keyboard

@Composable
private fun KeyboardScreen(model: AppViewModel, computer: Computer, snackbar: SnackbarHostState) {
    // What was typed since the cursor was last moved. Not saved anywhere, it may be a password.
    var text by remember { mutableStateOf("") }
    val focus = remember { FocusRequester() }
    fun edit(new: String) {
        model.type(computer, keystrokes(text, new))
        text = new
    }
    fun type(key: String) {
        model.type(computer, key)
        text = ""
    }
    LaunchedEffect(Unit) { focus.requestFocus() }
    LaunchedEffect(model.typingErrors) { text = "" }
    Page(
        stringResource(R.string.keyboard_of, computer.label), snackbar, model::back,
        actions = {
            IconButton({ model.show(Screen.Mouse(computer.fingerprint)) }) { Icon(R.drawable.ic_mouse, R.string.mouse) }
        },
    ) {
        Text(stringResource(R.string.keyboard_help))
        OutlinedTextField(
            text, ::edit, Modifier.fillMaxWidth().focusRequester(focus),
            label = { Text(stringResource(R.string.keyboard_hint)) },
            singleLine = true,
            keyboardOptions = KeyboardOptions(imeAction = ImeAction.Send),
            keyboardActions = KeyboardActions(onSend = { type(ENTER) }),
        )
        KeyRow {
            KeyButton("Esc", R.string.key_escape) { type(ESCAPE) }
            KeyButton("Tab", R.string.key_tab) { type(TAB) }
            KeyButton("⌫", R.string.key_backspace) {
                if (text.isEmpty()) type(BACKSPACE) else edit(text.substring(0, text.offsetByCodePoints(text.length, -1)))
            }
            KeyButton("⏎", R.string.key_enter) { type(ENTER) }
        }
        fun press(key: Key) {
            model.press(computer, key)
            text = ""
        }
        KeyRow {
            KeyButton("←", R.string.key_left) { press(Key.LEFT) }
            KeyButton("↑", R.string.key_up) { press(Key.UP) }
            KeyButton("↓", R.string.key_down) { press(Key.DOWN) }
            KeyButton("→", R.string.key_right) { press(Key.RIGHT) }
        }
        KeyRow {
            KeyButton(stringResource(R.string.home_short), R.string.key_home) { press(Key.HOME) }
            KeyButton(stringResource(R.string.end_short), R.string.key_end) { press(Key.END) }
            KeyButton(stringResource(R.string.delete_short), R.string.key_delete) { type(DELETE) }
        }
    }
}

@Composable
private fun KeyRow(content: @Composable RowScope.() -> Unit) =
    Row(Modifier.fillMaxWidth(), Arrangement.spacedBy(8.dp), content = content)

@Composable
private fun RowScope.KeyButton(text: String, @StringRes label: Int, onClick: () -> Unit) {
    val description = stringResource(label)
    FilledTonalButton(
        onClick, Modifier.weight(1f).clearAndSetSemantics {
            contentDescription = description
            role = Role.Button
            onClick { onClick(); true }
        },
        contentPadding = PaddingValues(4.dp),
    ) { Text(text, maxLines = 1) }
}

// Mouse

@Composable
private fun MouseScreen(model: AppViewModel, computer: Computer, snackbar: SnackbarHostState) {
    Page(
        stringResource(R.string.mouse_of, computer.label), snackbar, model::back,
        actions = {
            IconButton({ model.show(Screen.Keyboard(computer.fingerprint)) }) { Icon(R.drawable.ic_keyboard, R.string.keyboard) }
        },
        scrolls = false,
    ) {
        val description = stringResource(R.string.touchpad)
        Surface(
            Modifier.fillMaxWidth().weight(1f).systemGestureExclusion()
                .semantics { contentDescription = description }
                .touchpad(computer, { model.mouse(computer, it) }, { model.hold(computer, MouseButton.LEFT, it) }),
            shape = MaterialTheme.shapes.large, color = MaterialTheme.colorScheme.surfaceVariant,
        ) {
            Box(Modifier.padding(24.dp), Alignment.Center) {
                Text(stringResource(R.string.touchpad_help), style = MaterialTheme.typography.bodyMedium, textAlign = TextAlign.Center)
            }
        }
        KeyRow {
            for ((button, label) in listOf(
                MouseButton.LEFT to R.string.button_left, MouseButton.MIDDLE to R.string.button_middle,
                MouseButton.RIGHT to R.string.button_right,
            )) {
                HoldButton(computer, stringResource(label)) { model.hold(computer, button, it) }
            }
        }
    }
}

/** A button which can be held, also while another finger uses the touchpad. */
@Composable
private fun RowScope.HoldButton(key: Any, text: String, onHold: (Boolean) -> Unit) {
    var pressed by remember { mutableStateOf(false) }
    val colors = MaterialTheme.colorScheme
    Surface(
        Modifier.weight(1f).height(64.dp)
            .semantics {
                role = Role.Button
                onClick { onHold(true); onHold(false); true }
            }
            .pointerInput(key) {
                detectTapGestures(onPress = {
                    pressed = true
                    onHold(true)
                    try {
                        tryAwaitRelease()
                    } finally {
                        pressed = false
                        onHold(false)
                    }
                })
            },
        shape = MaterialTheme.shapes.medium, color = if (pressed) colors.primary else colors.secondaryContainer,
    ) {
        Box(contentAlignment = Alignment.Center) { Text(text, maxLines = 1) }
    }
}

/** Slow movements are precise, fast ones cross the screen. Takes dp and milliseconds, returns pixels of the computer. */
internal fun pointerMovement(pan: Offset, elapsed: Long): Offset =
    pan * (1f + (pan.getDistance() / elapsed * 1.5f).coerceAtMost(3f))

/**
 * Like the touchpad of a laptop: one finger moves the pointer, two turn the wheel, a tap clicks and a tap with two
 * fingers is the right button. Touching for a while holds the left button, to drag.
 */
@Composable
private fun Modifier.touchpad(key: Any, onEvent: (MouseEvent) -> Unit, onHold: (Boolean) -> Unit): Modifier {
    val haptic = LocalHapticFeedback.current
    return pointerInput(key) {
        var rest = Offset.Zero // less than a pixel, for the next time
        var wheel = Offset.Zero
        awaitEachGesture {
            val first = awaitFirstDown()
            val holdAt = first.uptimeMillis + viewConfiguration.longPressTimeoutMillis
            var time = first.uptimeMillis
            var fingers = 1
            var total = Offset.Zero
            var moving = false
            var held = false
            try {
                while (true) {
                    val event = if (moving || held || fingers > 1) {
                        awaitPointerEvent()
                    } else {
                        withTimeoutOrNull((holdAt - time).coerceAtLeast(1)) { awaitPointerEvent() }
                    }
                    if (event == null) {
                        held = true
                        haptic.performHapticFeedback(HapticFeedbackType.LongPress)
                        onHold(true)
                        continue
                    }
                    val down = event.changes.filter { it.pressed }
                    if (down.isEmpty()) break
                    fingers = maxOf(fingers, down.size)
                    val now = down.maxOf { it.uptimeMillis }
                    val elapsed = (now - time).coerceAtLeast(1)
                    time = now
                    // A finger which has just arrived didn't move
                    val pan = down.fold(Offset.Zero) { sum, change -> sum + change.positionChange() } / down.size.toFloat()
                    event.changes.forEach { it.consume() }
                    total += pan
                    if (!moving && !held) {
                        if (total.getDistance() < viewConfiguration.touchSlop) continue
                        moving = true
                    }
                    if (fingers == 1 || held) {
                        rest += pointerMovement(pan / density, elapsed)
                        val dx = rest.x.toInt()
                        val dy = rest.y.toInt()
                        rest -= Offset(dx.toFloat(), dy.toFloat())
                        if (dx != 0 || dy != 0) onEvent(MouseEvent(dx, dy))
                    } else if (down.size > 1) {
                        // What's on the screen follows the fingers
                        wheel += pan / (density * 24)
                        val x = wheel.x.toInt()
                        val y = wheel.y.toInt()
                        wheel -= Offset(x.toFloat(), y.toFloat())
                        if (x != 0 || y != 0) onEvent(MouseEvent(wheel = y, hwheel = -x))
                    }
                }
            } finally {
                if (held) onHold(false)
            }
            if (!held && !moving) onEvent(MouseEvent(button = if (fingers > 1) MouseButton.RIGHT else MouseButton.LEFT))
        }
    }
}

// Background

@Composable
private fun BackgroundScreen(model: AppViewModel, computer: Computer, snackbar: SnackbarHostState) {
    val context = LocalContext.current
    val api = remember(computer) { model.api(computer) }
    val images = remember(api) { ImageLoader.Builder(context).okHttpClient(api.client).build() }
    val picker = rememberLauncherForActivityResult(ActivityResultContracts.PickVisualMedia()) { photo ->
        if (photo != null) model.sendWallpaper(computer, photo)
    }
    LaunchedEffect(computer.fingerprint) { model.loadWallpapers(computer) }
    Page(stringResource(R.string.background_of, computer.label), snackbar, model::back, scrolls = false) {
        Button(
            { picker.launch(PickVisualMediaRequest(ActivityResultContracts.PickVisualMedia.ImageOnly)) },
            enabled = !model.changingWallpaper,
        ) { Text(stringResource(R.string.choose_photo)) }
        // Always there, so that the list doesn't move
        Box(Modifier.fillMaxWidth().height(4.dp)) {
            if (model.changingWallpaper) LinearProgressIndicator(Modifier.fillMaxWidth())
        }
        val wallpapers = model.wallpapers ?: return@Page
        wallpapers.slideshow?.let { slideshow ->
            Row(
                Modifier.fillMaxWidth().toggleable(slideshow, !model.changingWallpaper, Role.Switch) { model.setSlideshow(computer, it) },
                Arrangement.spacedBy(16.dp), Alignment.CenterVertically,
            ) {
                Column(Modifier.weight(1f)) {
                    Text(stringResource(R.string.slideshow), style = MaterialTheme.typography.titleMedium)
                    Text(stringResource(R.string.slideshow_help), style = MaterialTheme.typography.bodySmall)
                }
                Switch(slideshow, null, enabled = !model.changingWallpaper)
            }
        }
        LazyVerticalGrid(
            GridCells.Adaptive(150.dp), Modifier.fillMaxWidth().weight(1f),
            horizontalArrangement = Arrangement.spacedBy(12.dp), verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            // The ones of the user come first
            val (system, mine) = wallpapers.items.partition { it.kind == WallpaperKind.SYSTEM }
            val tile: @Composable LazyGridItemScope.(Wallpaper) -> Unit = { wallpaper ->
                val current = wallpaper.id == wallpapers.current
                Card(
                    { model.setWallpaper(computer, wallpaper) },
                    Modifier.semantics { selected = current },
                    enabled = !model.changingWallpaper,
                    border = if (current) BorderStroke(3.dp, MaterialTheme.colorScheme.primary) else null,
                ) {
                    AsyncImage(
                        api.thumbnailUrl(wallpaper), null, images,
                        Modifier.fillMaxWidth().aspectRatio(16f / 9), contentScale = ContentScale.Crop,
                    )
                    val name = when (wallpaper.kind) {
                        WallpaperKind.PREVIOUS -> stringResource(R.string.background_previous)
                        WallpaperKind.PHOTO -> stringResource(R.string.background_photo)
                        WallpaperKind.USER, WallpaperKind.SYSTEM -> wallpaper.name
                    }
                    Text(
                        name, Modifier.padding(8.dp), maxLines = 1, overflow = TextOverflow.Ellipsis,
                        fontWeight = if (current) FontWeight.Bold else null, style = MaterialTheme.typography.bodyMedium,
                    )
                }
            }
            for ((title, items) in listOf(R.string.my_backgrounds to mine, R.string.system_backgrounds to system)) {
                if (items.isEmpty()) continue
                item(title, { GridItemSpan(maxLineSpan) }) {
                    Text(stringResource(title), style = MaterialTheme.typography.titleMedium)
                }
                items(items, { it.id }, itemContent = tile)
            }
        }
    }
}

// A computer

@Composable
private fun LinkCard(@DrawableRes icon: Int, @StringRes label: Int, onClick: () -> Unit) {
    Card(onClick, Modifier.fillMaxWidth()) {
        Row(Modifier.padding(16.dp), Arrangement.spacedBy(16.dp), Alignment.CenterVertically) {
            Icon(icon)
            Text(stringResource(label), style = MaterialTheme.typography.titleMedium)
        }
    }
}

@Composable
private fun DetailsScreen(model: AppViewModel, computer: Computer, snackbar: SnackbarHostState) {
    var menu by remember { mutableStateOf(false) }
    var removing by remember { mutableStateOf(false) }
    WhileVisible(computer.fingerprint) { model.poll(computer.fingerprint) }
    Page(
        computer.label, snackbar, model::back,
        actions = {
            IconButton({ menu = true }) { Icon(R.drawable.ic_more, R.string.menu) }
            DropdownMenu(menu, { menu = false }) {
                DropdownMenuItem({ Text(stringResource(R.string.rename)) }, { model.show(Screen.Rename(computer.fingerprint)) })
                DropdownMenuItem(
                    { Text(stringResource(R.string.remove)) },
                    {
                        menu = false
                        removing = true
                    },
                )
            }
        },
    ) {
        when (val status = model.statuses[computer.fingerprint] ?: Status.Loading) {
            Status.Loading -> LinearProgressIndicator(Modifier.fillMaxWidth())
            Status.Offline -> {
                Notice(R.string.offline, R.string.offline_help)
                WakeControls(model, computer)
            }
            Status.NotReady -> {
                Notice(R.string.not_ready, R.string.not_ready_help)
                WakeControls(model, computer)
            }
            Status.Unpaired -> Notice(R.string.unpaired, R.string.unpaired_help)
            is Status.Online -> Controls(model, computer, status.state)
        }
    }
    if (removing) {
        Confirm(
            stringResource(R.string.confirm_remove, computer.label), R.string.confirm_remove_help, R.string.remove,
            { removing = false },
        ) { model.remove(computer) }
    }
}

@Composable
private fun WakeControls(model: AppViewModel, computer: Computer) {
    when {
        computer.wake == null -> Text(stringResource(R.string.wake_disabled), style = MaterialTheme.typography.bodySmall)
        computer.fingerprint in model.waking -> {
            Text(stringResource(R.string.waking))
            LinearProgressIndicator(Modifier.fillMaxWidth())
        }
        else -> {
            Button({ model.wake(computer) }) {
                Icon(R.drawable.ic_power)
                Spacer(Modifier.width(8.dp))
                Text(stringResource(R.string.turn_on))
            }
            Text(stringResource(R.string.wake_help), style = MaterialTheme.typography.bodySmall)
        }
    }
}

@Composable
private fun Notice(@StringRes title: Int, @StringRes text: Int) {
    Text(stringResource(title), style = MaterialTheme.typography.titleLarge)
    Text(stringResource(text))
}

@Composable
private fun Controls(model: AppViewModel, computer: Computer, state: ComputerState) {
    val updating = state.updates?.job?.state == JobState.RUNNING
    var asking by remember { mutableStateOf<PowerAction?>(null) }
    val api = remember(computer) { model.api(computer) }
    val context = LocalContext.current
    val images = remember(api) { ImageLoader.Builder(context).okHttpClient(api.client).build() }

    state.pending?.let { pending ->
        Card(Modifier.fillMaxWidth(), colors = CardDefaults.cardColors(MaterialTheme.colorScheme.errorContainer)) {
            Row(Modifier.padding(16.dp), verticalAlignment = Alignment.CenterVertically) {
                val text = if (pending.action == PowerAction.RESTART) R.string.pending_restart else R.string.pending_shutdown
                Text(stringResource(text, pending.remaining), Modifier.weight(1f), style = MaterialTheme.typography.titleMedium)
                Button({ model.cancelPower(computer) }) { Text(stringResource(R.string.cancel)) }
            }
        }
    }
    state.system?.let { SystemCard(it) }
    if (state.keyboard == true) {
        LinkCard(R.drawable.ic_keyboard, R.string.keyboard) { model.show(Screen.Keyboard(computer.fingerprint)) }
        if (state.mouse == true) LinkCard(R.drawable.ic_mouse, R.string.mouse) { model.show(Screen.Mouse(computer.fingerprint)) }
    } else if (state.keyboard == false) {
        Text(stringResource(R.string.keyboard_disabled), style = MaterialTheme.typography.bodySmall)
    }
    if (state.wallpaper == true) {
        LinkCard(R.drawable.ic_image, R.string.background) { model.show(Screen.Background(computer.fingerprint)) }
    } else if (state.wallpaper == false) {
        Text(stringResource(R.string.background_disabled), style = MaterialTheme.typography.bodySmall)
    }
    if (state.apps.isEmpty() && state.power.isEmpty() && state.updates == null && state.keyboard != true && state.wallpaper != true) {
        Text(stringResource(R.string.nothing_allowed))
        return
    }

    Text(stringResource(R.string.apps), style = MaterialTheme.typography.titleMedium)
    if (state.apps.isEmpty()) Text(stringResource(R.string.no_apps))
    for (app in state.apps) {
        Card({ model.launch(computer, app) }, Modifier.fillMaxWidth()) {
            Row(Modifier.padding(16.dp), Arrangement.spacedBy(16.dp), Alignment.CenterVertically) {
                val fallback: @Composable () -> Unit = { Icon(R.drawable.ic_app) }
                SubcomposeAsyncImage(
                    api.iconUrl(app), null, images, Modifier.size(40.dp),
                    loading = { fallback() }, error = { fallback() },
                )
                Text(app.name, style = MaterialTheme.typography.titleMedium)
            }
        }
    }

    if (state.power.isNotEmpty()) {
        Text(stringResource(R.string.power), style = MaterialTheme.typography.titleMedium)
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            for (action in state.power) {
                OutlinedCard({ asking = action }, Modifier.weight(1f), enabled = state.pending == null && !updating) {
                    Column(
                        Modifier.fillMaxWidth().padding(vertical = 16.dp),
                        Arrangement.spacedBy(8.dp), Alignment.CenterHorizontally,
                    ) {
                        Icon(action.icon)
                        Text(stringResource(action.label))
                    }
                }
            }
        }
    }
    state.updates?.let { UpdatesSection(it, state.pending == null) { upgrade -> model.update(computer, upgrade) } }
    asking?.let { action ->
        Confirm(stringResource(action.question, computer.label), action.warning(computer.wake != null), action.label, { asking = null }) {
            model.power(computer, action)
        }
    }
}

@Composable
private fun SystemCard(system: SystemState) {
    val context = LocalContext.current
    fun size(bytes: Long) = android.text.format.Formatter.formatShortFileSize(context, bytes)
    Card(Modifier.fillMaxWidth()) {
        Column(Modifier.padding(16.dp), Arrangement.spacedBy(12.dp)) {
            val temperature = system.temperature?.let { "$it °C" }
            if (system.cpu != null || temperature != null) {
                Meter(
                    stringResource(R.string.cpu),
                    listOfNotNull(system.cpu?.let { "$it%" }, temperature).joinToString(" · "),
                    system.cpu?.let { it / 100f },
                )
            }
            val usages = listOf(stringResource(R.string.memory) to system.memory) +
                system.disks.map { (path, usage) -> stringResource(R.string.disk, path) to usage }
            for ((label, usage) in usages) {
                val fraction = if (usage.total > 0) usage.used.toFloat() / usage.total else 0f
                Meter(label, stringResource(R.string.used_of, size(usage.used), size(usage.total)), fraction)
            }
            val minutes = system.uptime / 60
            val uptime = when {
                minutes >= 24 * 60 -> stringResource(R.string.days_hours, minutes / 1440, minutes / 60 % 24)
                else -> stringResource(R.string.hours_minutes, minutes / 60, minutes % 60)
            }
            Text(stringResource(R.string.uptime, uptime), style = MaterialTheme.typography.bodySmall)
        }
    }
}

@Composable
private fun Meter(label: String, value: String, fraction: Float?) {
    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
        Row {
            Text(label, Modifier.weight(1f))
            Text(value)
        }
        if (fraction != null) {
            LinearProgressIndicator(
                { fraction }, Modifier.fillMaxWidth(),
                color = if (fraction > .9f) MaterialTheme.colorScheme.error else MaterialTheme.colorScheme.primary,
            )
        }
    }
}

@Composable
private fun UpdatesSection(updates: Updates, enabled: Boolean, onStart: (upgrade: Boolean) -> Unit) {
    var asking by remember { mutableStateOf(false) }
    var expanded by rememberSaveable { mutableStateOf(false) }
    Text(stringResource(R.string.updates), style = MaterialTheme.typography.titleMedium)
    if (!updates.allowed) {
        Text(stringResource(R.string.updates_disabled))
        return
    }
    val job = updates.job
    if (job?.state == JobState.RUNNING) {
        val text = when {
            !job.upgrade -> R.string.refreshing
            job.phase == "download" -> R.string.downloading
            job.phase == "install" -> R.string.installing
            else -> R.string.preparing
        }
        Text(stringResource(text))
        if (job.upgrade && job.phase != "prepare") {
            LinearProgressIndicator({ job.percent / 100f }, Modifier.fillMaxWidth())
        } else {
            LinearProgressIndicator(Modifier.fillMaxWidth())
        }
        if (job.upgrade) Text(stringResource(R.string.dont_turn_off), style = MaterialTheme.typography.bodySmall)
        return
    }
    if (job?.state == JobState.FAILED) {
        val text = if (job.upgrade) R.string.upgrade_failed else R.string.refresh_failed
        Text(stringResource(text), color = MaterialTheme.colorScheme.error)
        job.error?.let { Text(it, style = MaterialTheme.typography.bodySmall) }
    }
    if (updates.restartNeeded) Text(stringResource(R.string.restart_needed), fontWeight = FontWeight.Bold)
    val items = updates.items
    when {
        items == null -> Text(stringResource(if (updates.checking) R.string.refreshing else R.string.unknown_updates))
        items.isEmpty() -> Text(stringResource(R.string.up_to_date))
        else -> {
            val security = items.count { it.type == "security" }
            Card({ expanded = !expanded }, Modifier.fillMaxWidth()) {
                Column(Modifier.padding(16.dp), Arrangement.spacedBy(8.dp)) {
                    Text(pluralStringResource(R.plurals.available, items.size, items.size))
                    if (security > 0) {
                        Text(stringResource(R.string.security, security), style = MaterialTheme.typography.bodySmall)
                    }
                    if (expanded) {
                        for (item in items) Text("${item.name} ${item.version}", style = MaterialTheme.typography.bodySmall)
                    } else {
                        Text(
                            stringResource(R.string.show_list), color = MaterialTheme.colorScheme.primary,
                            style = MaterialTheme.typography.labelLarge,
                        )
                    }
                }
            }
        }
    }
    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        if (!items.isNullOrEmpty()) Button({ asking = true }, enabled = enabled) { Text(stringResource(R.string.install)) }
        OutlinedButton({ onStart(false) }, enabled = enabled) { Text(stringResource(R.string.check_updates)) }
    }
    if (asking) {
        Confirm(stringResource(R.string.confirm_install), R.string.confirm_install_help, R.string.install, { asking = false }) {
            onStart(true)
        }
    }
}

private val PowerAction.icon
    get() = when (this) {
        PowerAction.SHUTDOWN -> R.drawable.ic_power
        PowerAction.RESTART -> R.drawable.ic_restart
        PowerAction.SUSPEND -> R.drawable.ic_suspend
    }

private val PowerAction.label
    get() = when (this) {
        PowerAction.SHUTDOWN -> R.string.shutdown
        PowerAction.RESTART -> R.string.restart
        PowerAction.SUSPEND -> R.string.suspend
    }

private val PowerAction.question
    get() = when (this) {
        PowerAction.SHUTDOWN -> R.string.confirm_shutdown
        PowerAction.RESTART -> R.string.confirm_restart
        PowerAction.SUSPEND -> R.string.confirm_suspend
    }

private fun PowerAction.warning(canWake: Boolean) = when {
    this != PowerAction.SUSPEND -> R.string.confirm_help
    canWake -> R.string.confirm_suspend_wake_help
    else -> R.string.confirm_suspend_help
}

@Composable
private fun Confirm(title: String, @StringRes text: Int, @StringRes button: Int, onDismiss: () -> Unit, onConfirm: () -> Unit) {
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text(title) },
        text = { Text(stringResource(text)) },
        confirmButton = {
            TextButton({
                onDismiss()
                onConfirm()
            }) { Text(stringResource(button)) }
        },
        dismissButton = { TextButton(onDismiss) { Text(stringResource(R.string.cancel)) } },
    )
}

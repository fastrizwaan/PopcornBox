package popcornbox.app

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.interaction.collectIsFocusedAsState
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.RowScope
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.scale
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import coil3.compose.AsyncImage

val Background = Color(0xff101114)
val Raised = Color(0xff23252b)
val Accent = Color(0xffe23b4b)
val Faint = Color(0xffa9adb8)

val Colors = darkColorScheme(primary = Accent, onPrimary = Color.White, background = Background, surface = Background, onBackground = Color(0xfff1f2f5), onSurface = Color(0xfff1f2f5),
    surfaceVariant = Raised, onSurfaceVariant = Faint, secondaryContainer = Raised)

/** Anything that can be chosen with a finger or a remote: what has the focus is outlined and a little larger. */
@Composable
fun Choice(onClick: () -> Unit, modifier: Modifier = Modifier, onLong: (() -> Unit)? = null, color: Color = Raised, radius: Dp = 10.dp, grow: Float = 1.04f, content: @Composable () -> Unit) {
    val source = remember { MutableInteractionSource() }
    val focused by source.collectIsFocusedAsState()
    val shape = RoundedCornerShape(radius)
    Box(modifier.scale(if (focused) grow else 1f).clip(shape).background(color).then(if (focused) Modifier.border(BorderStroke(3.dp, Color.White), shape) else Modifier)
        .combinedClickable(source, androidx.compose.material3.ripple(), onLongClick = onLong, onClick = onClick)) { content() }
}

@Composable
fun Press(text: String, modifier: Modifier = Modifier, strong: Boolean = false, onClick: () -> Unit) = Choice(onClick, modifier, color = if (strong) Accent else Raised, radius = 24.dp) {
    Box(Modifier.heightIn(min = 46.dp).padding(horizontal = 20.dp), Alignment.Center) { Text(text, color = Color.White, fontWeight = FontWeight.SemiBold, maxLines = 1) }
}

@Composable
fun Poster(title: Title, width: Dp?, onLong: (() -> Unit)? = null, onClick: () -> Unit) {
    Column(if (width != null) Modifier.width(width) else Modifier.fillMaxWidth()) {
        Choice(onClick, Modifier.fillMaxWidth().aspectRatio(2f / 3f), onLong, grow = 1.06f) {
            Box(Modifier.fillMaxSize(), Alignment.Center) {
                Text(title.name, Modifier.padding(8.dp), color = Faint, textAlign = TextAlign.Center, style = MaterialTheme.typography.bodySmall)
                if (title.poster.isNotEmpty()) AsyncImage(title.poster, null, Modifier.fillMaxSize(), contentScale = ContentScale.Crop)
                if (title.rating.isNotEmpty()) Text("★ ${title.rating}", Modifier.align(Alignment.TopEnd).padding(6.dp).background(Color(0xbb000000), RoundedCornerShape(6.dp)).padding(horizontal = 6.dp, vertical = 2.dp),
                    color = Color.White, style = MaterialTheme.typography.labelSmall)
                if (title.progress > 0f) Box(Modifier.align(Alignment.BottomStart).fillMaxWidth().height(5.dp).background(Color(0x99000000))) { Box(Modifier.fillMaxWidth(title.progress).fillMaxHeight().background(Accent)) }
            }
        }
        Text(title.name, Modifier.padding(top = 8.dp), maxLines = 1, overflow = TextOverflow.Ellipsis, style = MaterialTheme.typography.bodyMedium)
        val below = title.season?.let { s -> title.episode?.let { "S%02dE%02d".format(s, it) } } ?: title.year
        Text(below, color = Faint, style = MaterialTheme.typography.bodySmall)
    }
}

@Composable
fun Busy(text: String = "", modifier: Modifier = Modifier) = Row(modifier.padding(16.dp), Arrangement.spacedBy(14.dp), Alignment.CenterVertically) {
    CircularProgressIndicator(Modifier.size(26.dp), strokeWidth = 3.dp)
    if (text.isNotEmpty()) Text(text, color = Faint)
}

@Composable
fun Heading(text: String, modifier: Modifier = Modifier) = Text(text, modifier.padding(top = 22.dp, bottom = 10.dp), style = MaterialTheme.typography.titleLarge, fontWeight = FontWeight.SemiBold)

/** A line with a name, something below it, and buttons at its end. */
@Composable
fun Line(name: String, below: String, ends: @Composable RowScope.() -> Unit) = Row(
    Modifier.padding(vertical = 5.dp).fillMaxWidth().background(Color(0xff191b20), RoundedCornerShape(12.dp)).padding(14.dp), Arrangement.spacedBy(10.dp), Alignment.CenterVertically) {
    Column(Modifier.weight(1f)) {
        Text(name, maxLines = 2, overflow = TextOverflow.Ellipsis, fontWeight = FontWeight.Medium)
        if (below.isNotEmpty()) Text(below, color = Faint, maxLines = 2, overflow = TextOverflow.Ellipsis, style = MaterialTheme.typography.bodySmall)
    }
    ends()
}

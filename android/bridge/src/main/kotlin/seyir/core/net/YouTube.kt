package seyir.core.net

import okhttp3.OkHttpClient
import org.schabi.newpipe.extractor.NewPipe

/** Gives NewPipe its way to the web, when no plugin needed it before. */
fun readyForYouTube(client: OkHttpClient) {
    if (NewPipe.getDownloader() == null) NewPipe.init(NewPipeDownloader { client })
}

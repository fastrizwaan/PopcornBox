package com.lagradost.cloudstream3.utils

class Event<T> {
    private val observers = mutableSetOf<(T) -> Unit>()
    val size: Int get() = observers.size

    @Synchronized
    operator fun plusAssign(observer: (T) -> Unit) {
        observers.add(observer)
    }

    @Synchronized
    operator fun minusAssign(observer: (T) -> Unit) {
        observers.remove(observer)
    }

    operator fun invoke(value: T) {
        val snapshot = synchronized(this) { observers.toList() }
        for (observer in snapshot) observer(value)
    }
}

class EmptyEvent {
    private val observers = mutableSetOf<Runnable>()
    val size: Int get() = observers.size

    @Synchronized
    operator fun plusAssign(observer: Runnable) {
        observers.add(observer)
    }

    @Synchronized
    operator fun minusAssign(observer: Runnable) {
        observers.remove(observer)
    }

    operator fun invoke() {
        val snapshot = synchronized(this) { observers.toList() }
        for (observer in snapshot) observer.run()
    }
}

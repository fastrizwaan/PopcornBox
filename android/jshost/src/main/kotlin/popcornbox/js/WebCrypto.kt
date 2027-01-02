package popcornbox.js

import java.security.MessageDigest
import java.security.SecureRandom
import javax.crypto.Cipher
import javax.crypto.Mac
import javax.crypto.spec.GCMParameterSpec
import javax.crypto.spec.IvParameterSpec
import javax.crypto.spec.SecretKeySpec

/** The parts of crypto.subtle scrapers use: hashes, HMAC, AES and PBKDF2. */
internal object WebCrypto {
    private val random = SecureRandom()

    fun random(count: Int): ByteArray = ByteArray(count.coerceIn(0, 65536)).also(random::nextBytes)

    /** [name] is a hash ("SHA-256") or an AES mode; [number] the GCM tag's bits, or PBKDF2's rounds. */
    fun run(operation: String, name: String, key: ByteArray?, data: ByteArray, extra: ByteArray?, number: Int, authenticated: ByteArray?): ByteArray = when (operation) {
        "digest" -> MessageDigest.getInstance(name).digest(data)
        "hmac" -> hmac(name, key!!).doFinal(data)
        "encrypt", "decrypt" -> cipher(operation == "encrypt", name, key!!, extra!!, number)
            .apply { authenticated?.let(::updateAAD) }.doFinal(data)
        "pbkdf2" -> pbkdf2(hmac(name, key!!), data, number)
        else -> throw IllegalArgumentException("Not supported: $operation")
    }

    private fun hmac(hash: String, key: ByteArray): Mac {
        val algorithm = "Hmac" + hash.replace("-", "")
        // Java refuses an empty key; zero bytes mean the same to HMAC.
        return Mac.getInstance(algorithm).apply { init(SecretKeySpec(if (key.isEmpty()) ByteArray(1) else key, algorithm)) }
    }

    private fun cipher(encrypt: Boolean, name: String, key: ByteArray, iv: ByteArray, tagBits: Int): Cipher {
        val (mode, spec) = when (name) {
            "AES-GCM" -> "AES/GCM/NoPadding" to GCMParameterSpec(tagBits, iv)
            "AES-CBC" -> "AES/CBC/PKCS5Padding" to IvParameterSpec(iv)
            "AES-CTR" -> "AES/CTR/NoPadding" to IvParameterSpec(iv)
            else -> throw IllegalArgumentException("Not supported: $name")
        }
        return Cipher.getInstance(mode).apply { init(if (encrypt) Cipher.ENCRYPT_MODE else Cipher.DECRYPT_MODE, SecretKeySpec(key, "AES"), spec) }
    }

    /** One block of PBKDF2 per call: web.js puts the block's number behind the salt and joins them. */
    private fun pbkdf2(mac: Mac, saltAndBlock: ByteArray, rounds: Int): ByteArray {
        var u = mac.doFinal(saltAndBlock)
        val sum = u.copyOf()
        repeat(rounds - 1) {
            u = mac.doFinal(u)
            for (i in sum.indices) sum[i] = (sum[i].toInt() xor u[i].toInt()).toByte()
        }
        return sum
    }
}

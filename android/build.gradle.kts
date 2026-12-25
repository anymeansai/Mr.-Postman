// The Android app around the same program as on the Mac: Python (Chaquopy) in a service, its page in a window. See README.md.

plugins {
    id("com.android.application") version "9.3.1"
    id("com.chaquo.python") version "17.2.0"
}

val version = Regex("VERSION = \"(.*)\"").find(file("../postman/__init__.py").readText())!!.groupValues[1]
fun asked(name: String) = providers.gradleProperty(name).orNull
val good = asked("good") != null  // the real one. Without it this makes a copy for trying, which can lie beside it

android {
    namespace = "io.github.anymeansai.mrpostman"
    compileSdk = 36
    defaultConfig {
        applicationId = "io.github.anymeansai.mrpostman"
        // Never without an ending: the bare name stays unused, so that it can still be registered with Google (README.md).
        applicationIdSuffix = if (good) ".app" else ".dev"
        manifestPlaceholders["label"] = if (good) "Mr. Postman" else "Mr. Postman try"
        minSdk = 29
        targetSdk = 36
        versionName = version
        versionCode = asked("number")?.toInt() ?: 1  // has to rise with every download
        ndk { abiFilters += (asked("abi") ?: "arm64-v8a").split(",") }
        // The workflow's own test starts the program with pretended services in place of the real ones (try/python).
        resValue("string", "start", if (asked("pretend") != null) "pretend" else "postman.androidapp")
    }
    buildFeatures { resValues = true }
    signingConfigs {
        create("own") {  // for this build only. The key for good never comes near a build, see sign.sh
            storeFile = file("build/try.p12")
            storePassword = "try-only"
            keyAlias = "app"
            keyPassword = "try-only"
        }
    }
    buildTypes { release { signingConfig = signingConfigs["own"] } }
    compileOptions { sourceCompatibility = JavaVersion.VERSION_17; targetCompatibility = JavaVersion.VERSION_17 }
    // ffmpeg is a program and not a library. Only when it is unpacked at install there is a file that can be started.
    packaging { jniLibs { useLegacyPackaging = true; keepDebugSymbols += "**/libffmpeg.so" } }
    lint { checkReleaseBuilds = false }
}

// The scanner is a part of Google Play services on the phone. This is only what asks for it, no account needed.
dependencies {
    implementation("com.google.android.gms:play-services-code-scanner:16.1.0")
    implementation("com.google.android.gms:play-services-base:18.11.1")  // to have it fetched early
}

chaquopy {
    defaultConfig {
        version = "3.13"
        pip {
            options("--no-index", "--find-links", "wheels")  // what packages.sh has checked and pillow.sh has built, and nothing else
            install("-r", "build/requirements.txt")
        }
    }
    sourceSets.getByName("main") { if (asked("pretend") != null) srcDir("try/python") }
}

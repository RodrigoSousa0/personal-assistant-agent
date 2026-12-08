# Add project specific ProGuard rules here.
# You can control the set of applied configuration files using the
# proguardFiles setting in build.gradle.
#
# For more details, see
#   http://developer.android.com/guide/developing/tools/proguard.html

# If your project uses WebView with JS, uncomment the following
# and specify the fully qualified class name to the JavaScript interface
# class:
#-keepclassmembers class fqcn.of.javascript.interface.for.webview {
#   public *;
#}

# Uncomment this to preserve the line number information for
# debugging stack traces.
#-keepattributes SourceFile,LineNumberTable

# If you keep the line number information, uncomment this to
# hide the original source file name.
#-renamesourcefileattribute SourceFile

# jmdns (capacitor-zeroconf) logs through slf4j; the optional binding is absent, so R8 must not fail on it.
-dontwarn org.slf4j.impl.StaticLoggerBinder

# ML Kit finds its registrars by name from the manifest and builds them by reflection, so R8 must
# keep their no-argument constructors; without this the release app crashes on "Pair with QR".
-keep class * implements com.google.firebase.components.ComponentRegistrar { <init>(); }

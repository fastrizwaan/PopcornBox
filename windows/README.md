# PopcornBox on Windows: the video test

The first step of a Windows version: a small program that shows whether a GTK
window plays video there, drawn as in PopcornBox's own window. It is not
PopcornBox.

The workflow "Windows video test" builds it, runs it on a clean PATH with a
software OpenGL (build machines have no graphics card) and fails when no moving
picture reached the window. Its download is `PopcornBox-video-test`: unpack it
and start `PopcornBox video test.exe`. "Copy the report" gives what it found;
the log is `%LOCALAPPDATA%\PopcornBoxVideoTest\log.txt`.

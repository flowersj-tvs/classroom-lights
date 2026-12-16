-- Classroom Lights launcher (no Terminal needed).
-- Double-click: starts lights.py in the background and opens the control page.
-- Quit (Classroom Lights > Quit, or Cmd-Q): asks first, then the lights fade to dark.
-- Lives in the ClassroomLights folder, next to lights.py.
-- No properties/globals on purpose, so the app never rewrites itself.

on run
	set folderPath to my findFolder()
	if folderPath is "" then
		display alert "Can't find Classroom Lights" message "Keep this app in the ClassroomLights folder, next to lights.py." as critical
		quit
		return
	end if
	if my serverPID() is "" then
		set py to my findPython()
		if py is "" then
			display alert "Python 3 isn't installed" message "Classroom Lights needs Python 3. Ask IT to install Apple's Command Line Tools, then try again." as critical
			quit
			return
		end if
		-- Background only Python. A backgrounded && chain holds the AppleScript pipes open.
		set f to quoted form of folderPath
		do shell script "cd " & f & " || exit 1; echo \"Started $(date) using " & py & "\" > lights.log || exit 1; nohup " & quoted form of py & " -u lights.py --no-browser </dev/null >> lights.log 2>&1 &"
	end if
	my openConsole()
end run

on reopen
	my openConsole()
end reopen

on openConsole()
	-- A listening socket alone does not mean the page is ready.
	repeat 40 times
		set ready to do shell script "/usr/bin/curl -q --noproxy '*' -fs --max-time 1 -o /dev/null http://127.0.0.1:8765/ && echo yes || echo no"
		if ready is "yes" then
			try
				do shell script "/usr/bin/open 'http://localhost:8765/'"
			on error errText
				display alert "Open Classroom Lights in your browser" message "Visit http://localhost:8765/" & return & errText
			end try
			return
		end if
		delay 0.25
	end repeat
	if my serverPID() is "" then
		my showProblem("Classroom Lights couldn't start.", my findFolder())
	else
		display alert "Classroom Lights is not responding" message "Try clicking the Dock icon again in a moment."
	end if
end openConsole

-- Every few seconds: if the lights program stopped on its own, say so.
on idle
	if my serverPID() is "" then
		my showProblem("Classroom Lights stopped unexpectedly.", my findFolder())
		return 1
	end if
	return 5
end idle

on quit
	set pid to my serverPID()
	if pid is not "" then
		try
			display dialog "Stop Classroom Lights?" & return & return & "The lights will fade to dark." buttons {"Keep Running", "Stop"} default button "Keep Running" cancel button "Keep Running" with title "Classroom Lights" with icon caution
		on error number -128
			return -- keep running
		end try
		-- polite stop: the program sends a blackout, then exits
		do shell script "kill " & pid & " 2>/dev/null; for i in 1 2 3 4 5 6 7 8 9 10; do sleep 0.3; kill -0 " & pid & " 2>/dev/null || exit 0; done; kill -9 " & pid & " 2>/dev/null; true"
	end if
	continue quit
end quit

-- ---- helpers ----
on serverPID()
	return do shell script "/usr/sbin/lsof -nP -tiTCP:8765 -sTCP:LISTEN 2>/dev/null | head -1 || true"
end serverPID

on findFolder()
	set here to do shell script "dirname " & quoted form of (POSIX path of (path to me))
	repeat with p in {here, (POSIX path of (path to home folder)) & "Desktop/ClassroomLights"}
		set p to p as text
		if (do shell script "test -f " & quoted form of (p & "/lights.py") & " || exit 1; echo yes || echo no") is "yes" then return p
	end repeat
	return ""
end findFolder

on findPython()
	return do shell script "for p in /opt/homebrew/bin/python3 /usr/local/bin/python3 /usr/bin/python3; do if [ -x \"$p\" ] && \"$p\" -c 'import sys; sys.exit(sys.version_info < (3, 7))' 2>/dev/null; then echo \"$p\"; exit 0; fi; done; true"
end findPython

on showProblem(msg, folderPath)
	set details to ""
	if folderPath is not "" then
		set details to do shell script "tail -8 " & quoted form of (folderPath & "/lights.log") & " 2>/dev/null || true"
	end if
	display alert msg message details & return & return & "(Full details are in lights.log in the ClassroomLights folder.)" as warning
	quit
end showProblem

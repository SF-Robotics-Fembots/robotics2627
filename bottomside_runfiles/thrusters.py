import json #decodes joystick messages
import math #has math functions so you can do more complex calculations
import select
import socket #connects topside and bottomside/ client and server
import time #delays code for a certain amount of time
from contextlib import ExitStack # allows for the management of multiple context managers in a single block, ensuring that resources are properly cleaned up even if an error occurs. This is useful for managing network connections and file streams in this code.

TELEMETRY_PORT = 7071
CONTROL_TIMEOUT_SECONDS = 0.4
MAX_CONTROL_LINE_BYTES = 4096


def read_latest_control_line(control_socket, pending_data, timeout):
	if b"\n" not in pending_data:
		readable, _, _ = select.select([control_socket], [], [], timeout)
		if not readable:
			return None, pending_data

	while True:
		try:
			chunk = control_socket.recv(4096)
		except BlockingIOError:
			break
		if not chunk:
			raise ConnectionError("Joystick client disconnected")
		pending_data.extend(chunk)
		if select.select([control_socket], [], [], 0)[0] == []:
			break

	lines = pending_data.split(b"\n")
	if any(len(line) > MAX_CONTROL_LINE_BYTES for line in lines):
		raise ValueError("Joystick control message exceeds maximum line length")
	if len(lines) == 1:
		return None, pending_data

	pending_data[:] = lines[-1]
	return lines[-2].rstrip(b"\r"), pending_data

#set_neutral overall sets every thruster channel to the same neutral PWM signal
def set_neutral(thruster_channels, neutral_pwm): # defines the function; thruster_channels is a collection of PWN channels
	neutral_duty = int(neutral_pwm / 10000 * 65536) # sets the PWM frequency to about 100 Hz, 
	#giving a 10000 microsecond period. so a neutral value of 1500 becomes a duty-cycle value of about 9830
	failures = []
	for thruster_num, channel in enumerate(thruster_channels, start=1):
		try:
			channel.duty_cycle = neutral_duty
		except Exception as exc:
			failures.append((thruster_num, exc))
	if failures:
		details = "; ".join(
			f"T{thruster_num}: {exc}" for thruster_num, exc in failures
		)
		raise RuntimeError(f"Failed to set neutral on {len(failures)} thruster(s): {details}") from failures[0][1]

# Converts a pulse width in microseconds to a duty cycle and applies it to one channel.
def set_throttle(channel, throttle_in):
	channel.duty_cycle = int(throttle_in / 10000 * 65536)

# ajusts the PWM value to account for startup compensation thresholds, ensuring that the thruster starts moving as expected. 
# It takes into account the neutral PWM value and applies the appropriate compensation based on whether the input PWM is above or below neutral.
def apply_startup_compensation(pwm, thresholds, neutral_pwm): # pwm - comamand to adjust, thresholds - dictionary with positive and negative compensation values, neutral_pwm - the neutral PWM value for the thruster
	if pwm == neutral_pwm:
		return neutral_pwm #if the command is exactly neutral, return the neutral value without any compensation
	if pwm > neutral_pwm: #if its above neutral, apply positive compensation
		return pwm + (thresholds["positive"] - neutral_pwm)
	return pwm - (neutral_pwm - thresholds["negative"]) #same thing for negative but in opposite direction

#keeps a PWM command within an optional range of limits. 
# If no limits are provided, the PWM command is returned unchanged. 
# This function ensures that the PWM value does not exceed specified minimum and maximum bounds, 
# which can be important for protecting hardware or ensuring safe operation.
def clamp_pwm(pwm, limits): #pwm - value to check, limits - either None or a tuple containing (min_pwm, max_pwm)
	if limits is None:
		return pwm #if no limits are provided, return the original PWM value
	min_pwm, max_pwm = limits #unpack the minimum and maximum PWM values from the limits tuple
	return max(min_pwm, min(max_pwm, pwm)) # ensures that the PWM value is not less than min_pwm and not greater than max_pwm.
	# bounds the commanded value; doesn't confirm the limoits are appropriate for the connected thruster of ESC


def clamp_pwms(pwm_values, limits): #pwm_values - list of PWM values to check, limits - list of tuples containing (min_pwm, max_pwm) for each corresponding PWM value
	return [ #starts bulding and returning a new list of clamped PWM values
		clamp_pwm(pwm, limits[index]) #clamps each PWM value using the corresponding limits for that index
		for index, pwm in enumerate(pwm_values) #enumerate() provides both the index and the value of each PWM in pwm_values, allowing the function to apply the correct limits to each PWM value
	]


def compensate_and_clamp_pwms(pwm_values, startup_thresholds, neutral_pwm, limits): # defines a function that applies startup compensation to a list of PWM values and then clamps them within specified limits. 
	# It takes four parameters: pwm_values (list of PWM values to adjust), startup_thresholds (list of dictionaries containing positive and negative compensation thresholds for each thruster), neutral_pwm (the neutral PWM value for the thrusters), and limits (list of tuples specifying the min and max PWM values for each thruster).
	compensated_values = [
		apply_startup_compensation(pwm, startup_thresholds[index], neutral_pwm) #applies startup compensation to each PWM value using the corresponding thresholds and the neutral PWM value. This ensures that each thruster receives the appropriate compensation based on its specific characteristics.
		for index, pwm in enumerate(pwm_values)#enumerate() provides both the index and the value of each PWM in pwm_values, allowing the function to apply the correct startup thresholds to each PWM value
	]
	return clamp_pwms(compensated_values, limits) # returns the clamped PWM values


# Converts a joystick input into a thruster command using its axis deadzone.
def calc_with_deadzone(joy_value, thruster_num, direction, deadzone, adjustment): # defines a function that calculates the adjusted thruster command based on joystick input, taking into account a deadzone and an adjustment factor. The function takes five parameters: joy_value (the raw joystick input), thruster_num (the index of the thruster being controlled), direction (a list indicating the direction for each thruster), deadzone (the range around zero where joystick input is ignored), and adjustment (a value to adjust the output when outside the deadzone).
	if -deadzone <= joy_value <= deadzone: # checks if the joystick input is within the deadzone range. If it is, the function returns 0, indicating no movement for that thruster.
		return 0 # returns 0 if the joystick input is within the deadzone range
	adjusted_value = joy_value - ((abs(joy_value) / joy_value) * adjustment) # calculates the adjusted joystick value by subtracting the adjustment factor from the raw joystick input. The adjustment is applied in the direction of the joystick input (positive or negative) to ensure that the output is appropriately scaled.
	return adjusted_value * direction[thruster_num] # returns the final adjusted value for the thruster command, taking into account the direction for the specific thruster. This ensures that the thruster responds correctly to the joystick input while respecting the deadzone and adjustment factors.


def calcHorizontal(joyValue, thrusterNum, direction):
	return calc_with_deadzone(joyValue, thrusterNum, direction, 5, 5)


def calcVertical(joyValue, thrusterNum, direction):
	return calc_with_deadzone(joyValue, thrusterNum, direction, 15, 10)


def main(ip_server, shield):

	#setting up the median of the 'off' values for the thrusters
	horiz_off_value = 1500
	horiz_thrust_offset = 0
	vert_off_value = 1500
	vert_thrust_offset = 0
	neutral_pwm = 1500 #sets neutral to 1500
	max_horizontal_thrust = 50
	max_vertical_thrust = 50
	# This caps aggregate PWM distance from neutral, not measured electrical power.
	max_total_pwm_delta_us = 1200
	roll_scale = 85
	# Assumes T5/T6 are mounted left/right: together they provide heave,
	# and differential thrust provides roll.
	vertical_roll_signs = [1, -1]

	#add this to control/config panel
	thruster_startup_pwm = [
		{"positive": 1510, "negative": 1460},  # T1
		{"positive": 1510, "negative": 1465},  # T2
		{"positive": 1555, "negative": 1445},  # T3
		{"positive": 1560, "negative": 1455},  # T4
		{"positive": 1560, "negative": 1445},  # T5
		{"positive": 1560, "negative": 1450},  # T6
	]

	#add this to control/config panel
	thruster_pwm_limits = [
		None,          # T1
		None,          # T2
		None,          # T3
		None,          # T4
		(1165, 1825),  # T5
		(1165, 1825),  # T6
	]
	dynamic_change = 999

	#MODE1_REG = 0x00

	#debug! make more laters
	debug_l2 = 0

	#add to config/control panel
	#rotation compensation
	rot_comp = 0#was -0.08
	slide_comp =0 #0.19

	# remember to change the channel numbers once told
	shield_channels = [8, 12, 13, 11, 9, 14]
	thruster_channels = [shield.channels[channel] for channel in shield_channels]

	set_neutral(thruster_channels, neutral_pwm)
	print("about to connect")

	clientSocket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
	try:
		clientSocket.settimeout(1.0)
		clientSocket.connect((ip_server, 9090))
		clientSocket.setblocking(False)
	except OSError as exc:
		clientSocket.close()
		set_neutral(thruster_channels, neutral_pwm)
		raise ConnectionError(f"Could not connect to topside at {ip_server}:9090") from exc
	telemetry_socket = None
	try:
		telemetry_socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
		telemetry_address = (ip_server, TELEMETRY_PORT)
		print("connected")
		pending_control_data = bytearray()
		last_valid_control_at = time.monotonic()
		failsafe_active = True
		prevX = 0
		prevY = 0
		prevV = 0
		prevR = 0
		#everytime data is sent, previous values are set to 0 (updates & loops values)

		direction = 1

		# main loop
		while True:
			try:
				time_until_failsafe = CONTROL_TIMEOUT_SECONDS - (
					time.monotonic() - last_valid_control_at
				)
				read_timeout = (
					max(0, time_until_failsafe)
					if time_until_failsafe > 0
					else CONTROL_TIMEOUT_SECONDS
				)
				try:
					message, pending_control_data = read_latest_control_line(
						clientSocket, pending_control_data, read_timeout
					)
				except OSError as exc:
					raise ConnectionError("Control connection lost") from exc
				if (
					not failsafe_active
					and time.monotonic() - last_valid_control_at
					>= CONTROL_TIMEOUT_SECONDS
				):
					set_neutral(thruster_channels, neutral_pwm)
					failsafe_active = True
					print("Control input stale; thrusters set to neutral")
				if message is None:
					continue
				try:
					dataFraud = message.decode("utf-8").strip()
					thrusterMovements = json.loads(dataFraud)
					if not isinstance(thrusterMovements, dict):
						raise ValueError("Joystick message must be a JSON object")
					direction_command = thrusterMovements.get("direction")
					if direction_command not in ("a", "b", "c"):
						raise ValueError(
							f"Direction must be 'a', 'b', or 'c'; got {direction_command!r}"
						)

					speed_keys = (
						"x_speed",
						"y_speed",
						"r_speed",
						"v_speed",
						"roll_speed",
					)
					speeds = [thrusterMovements.get(key) for key in speed_keys]
					if any(
						isinstance(value, bool)
						or not isinstance(value, (int, float))
						or not math.isfinite(value)
						or not -1 <= value <= 1
						for value in speeds
					):
						raise ValueError("Joystick speeds must be finite numbers in [-1, 1]")
				except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
					print(f"Ignoring invalid joystick message: {exc}")
					continue

				control_received_at = time.monotonic()

				thrusterMovements = dict(zip(speed_keys, map(float, speeds)))
				#print(thrusterMovements)
				#time.sleep(1)
				if debug_l2: print("datafraud: " + dataFraud)
				#data = (clientSocket.recv(1024)).decode()

				print(f"Loop Start -------------------------------------------------")



				#x_speed = x_speed[1:]
				#[1:]: used for inverse orders/directions
				x_speed = thrusterMovements['x_speed']
				x_speed = float(x_speed)

				#y_speed = data[data.find('y'):data.find('r')]
				#y_speed = y_speed[1:]
				y_speed = thrusterMovements['y_speed']
				y_speed = float(y_speed)

				#r_speed = data[data.find('r'):data.find('v')]
				#r_speed = r_speed[1:]
				r_speed = thrusterMovements['r_speed']
				r_speed = float(r_speed)

				#v_speed = data[data.find('v'):data.find('x')]
				#v_speed = v_speed[1:]
				v_speed = thrusterMovements['v_speed']
				v_speed = float(v_speed)
				roll_speed = thrusterMovements["roll_speed"]


				#lines 157-190: translates first measured joystick values, which comes as a float, from top side
				#then, the float goes through a char*
				#the float is translated through the char* (via parsing) into another float that the top computer can understand&receive

				diffX = x_speed - prevX
				diffY = y_speed - prevY
				diffR = r_speed - prevR
				diffV = v_speed - prevV
				#finding difference of speeds to evaluate which ones need power limiting
				#values used in next if statement
				print(f"Time:{time.time()} | from topside - x_speed: {x_speed} | prevX: {prevX} |  y_speed: {y_speed} | prevY: {prevY}")

	#MOD: diffValue = value_speed - prevValue

			# 	if (abs(diffX) > dynamic_change):
			# 		x_speed = prevX + ((diffX/abs(diffX)) * dynamic_change)
			# 	if (abs(diffY) > dynamic_change):
			# 		y_speed = prevY + ((diffY/abs(diffY)) * dynamic_change)
			# 	if (abs(diffR) > dynamic_change):
			# 		r_speed = prevR + ((diffR/abs(diffR)) * dynamic_change)
			# 	if (abs(diffV) > dynamic_change):
			# 		v_speed = prevV + ((diffV/abs(diffV)) * dynamic_change)
			# #helps manage power
			#if diffvalue is greater than .05, then it will assign speed a lower values by multiplying diffValue by .1
				print(f"Time:{time.time()} | after-adjusment x_speed:{x_speed} | y_speed:{y_speed} | r_speed:{r_speed} | v_speed:{v_speed}")

				prevX = x_speed
				prevY = y_speed
				prevR = r_speed
				prevV = v_speed

	#MOD: prevValue = value_speed

				# multiplies original values by 100 (necessary for calculations)
				x_speed = int((x_speed)*50)
				y_speed = int((y_speed)*50)
				r_speed = int((r_speed)*25)
				v_speed = int(v_speed * 85)
				roll_speed = int(roll_speed * roll_scale)

				#print("R Speed: " + str(r_speed))
				#rotation compensation :(
				r_speed = int(r_speed + rot_comp * y_speed)
				r_speed = int(r_speed + slide_comp * x_speed)

			# Apply direction from the same joystick snapshot as the speed values.
				if direction_command == "a":
					direction = 1
				elif direction_command == "b":
					direction = -1
				if debug_l2: print(direction_command)
				if debug_l2: print(direction)


				#xDirArray = [-1*direction, 1*direction, -1*direction, 1*direction]
				#yDirArray = [1*direction, 1*direction, -1*direction, -1*direction]
				#rDirArray = [-1, 1, 1, -1]
				#third thruster is now cw so the signs got flipped


	            #REMEMBER TO TEST THESE NOW
				# FWD/BACK is "Y", SIDE TO SIDE is "X"
				# this is thruster 1 (front right), 2 (back right), 3 (front left), 4 (back left)
				# THIS IS FOR THRUSTER MOUNTING- CW/CCW is below (clock_array)

				yDirArray = [1*direction, -1*direction, 1*direction, -1*direction]
				xDirArray = [-1*direction, -1*direction, 1*direction, 1*direction]
				rDirArray = [-1, 1, 1, -1]
				# CHECK HARDWARE: Verify each vertical ESC/motor direction.
				vDirArray = [1] * len(vertical_roll_signs)

				# array for each horizontal thruster value
				oldThrusterVals = [0, 0, 0, 0]
				# array for each vertical thruster value
				oldVertThrusterVals = [0] * len(vertical_roll_signs)

				# loop to collect value for each thruster using horizontal calculation function
				for tNum in range(0,4):
					#goes through code four times
					oldThrusterVals[tNum] = int((calcHorizontal(x_speed, tNum, xDirArray) + calcHorizontal(y_speed, tNum, yDirArray) + calcHorizontal(r_speed, tNum, rDirArray)))
				# loop to collect value for each thruster using vertical calculation function
				for vNum, roll_sign in enumerate(vertical_roll_signs):
					combined_vertical = v_speed + roll_speed * roll_sign
					oldVertThrusterVals[vNum] = int(
						calcVertical(combined_vertical, vNum, vDirArray)
					)

				clockArray = [1, -1, 1, 1]    #1 for CW, -1 for CCW
				# CHECK HARDWARE: Verify/reverse these signs after testing each vertical thruster.
				clockVertArray = [1] * len(vertical_roll_signs)

				thrusterVals = [0, 0, 0, 0]
				vertThrusterVals = [0] * len(vertical_roll_signs)

				for tNum in range(0, 4):
					thrusterVals[tNum] = int(oldThrusterVals[tNum] * clockArray[tNum])

				for vNum in range(len(vertical_roll_signs)):
					vertThrusterVals[vNum] = int(oldVertThrusterVals[vNum] * clockVertArray[vNum])

			# original print
				# adjusting range
				max_thruster = 0
				for thrusters in range(0,4):
					max_thruster = max(max_thruster, abs(thrusterVals[thrusters]))

				if (max_thruster != 0) and (max_thruster >= max_horizontal_thrust):
					for thrusters in range(0, 4):
						thrusterVals[thrusters] = int(thrusterVals[thrusters] * (max_horizontal_thrust / max_thruster))
						#lines 284-291: finds the maximum value of all throttle values, then limits them if needed

				max_vert_thruster = 0
				for vertThrusters in range(len(vertThrusterVals)):
					max_vert_thruster = max(max_vert_thruster, abs(vertThrusterVals[vertThrusters]))

				if (max_vert_thruster != 0) and (max_vert_thruster >= max_vertical_thrust):
					for vertThrusters in range(len(vertThrusterVals)):
						vertThrusterVals[vertThrusters] = int(vertThrusterVals[vertThrusters] * (max_vertical_thrust / max_vert_thruster))


				# new lists for the adjusted values for our power functions
				powerThrusterVals = [0, 0, 0, 0]
				powerVertThrusterVals = [0] * len(vertical_roll_signs)

				# both for loops adjust the range of the thrusters to 1000-2000
				for thrusters in range(0, 4):
					if (thrusterVals[thrusters] == 0):
						powerThrusterVals[thrusters] = horiz_off_value
					else:
						#powerThrusterVals[thrusters] = 1489 + (((abs(thrusterVals[thrusters]))/thrusterVals[thrusters]) * (25 + (thrusterVals[thrusters] * 4.64)))
						powerThrusterVals[thrusters] = horiz_off_value + ((abs(thrusterVals[thrusters])/thrusterVals[thrusters]) * horiz_thrust_offset) + (thrusterVals[thrusters] * 7.0)
				#was 25 and 4.64
				#using 1489 because 1489 = median of thruster calibration (all thrusters stop at 1489)
				for vertThrusters in range(len(vertThrusterVals)):
					if debug_l2: print(vertThrusterVals[vertThrusters])
					if (vertThrusterVals[vertThrusters] == 0):
						powerVertThrusterVals[vertThrusters] = vert_off_value
					else:
						#powerVertThrusterVals[vertThrusters] = 1489 + (((abs(vertThrusterVals[vertThrusters]))/vertThrusterVals[vertThrusters]) * (25 + (vertThrusterVals[vertThrusters] * 4.64)))
						powerVertThrusterVals[vertThrusters] = vert_off_value + ((abs(vertThrusterVals[vertThrusters])/vertThrusterVals[vertThrusters]) * vert_thrust_offset) + (vertThrusterVals[vertThrusters] * 7.0)
						#changed from *25 to *50 because verts on this year's robot have a 50 uS deadzone & horizontals only have 25 uS deadzone on each side of center
						#abs(vertThrusterVals[vertThrusters]) just tells direction



				#print("third print")
				#debug_l2 = 1

				#made changes starting here for duty cycle
				if debug_l2: print(powerThrusterVals)

				#Combine horizontal and vertical thruster values
				allPowerVals = powerThrusterVals + powerVertThrusterVals
				compensatedPowerVals = compensate_and_clamp_pwms(
					allPowerVals, thruster_startup_pwm, neutral_pwm, thruster_pwm_limits
				)
				neutralValues = (
					[horiz_off_value] * len(powerThrusterVals)
					+ [vert_off_value] * len(powerVertThrusterVals)
				)
				total_pwm_delta_us = sum(
					abs(value - neutral)
					for value, neutral in zip(compensatedPowerVals, neutralValues)
				)
				print(f"Aggregate PWM delta: {total_pwm_delta_us:.1f} us")
				if total_pwm_delta_us > max_total_pwm_delta_us:
					scale = max_total_pwm_delta_us / total_pwm_delta_us
					print(f"Aggregate PWM scale: {scale:.3f}")
					compensatedPowerVals = [
						neutral + (value - neutral) * scale
						for value, neutral in zip(compensatedPowerVals, neutralValues)
					]
					compensatedPowerVals = clamp_pwms(
						compensatedPowerVals, thruster_pwm_limits
					)

				# Combine corresponding thruster objects
				# Apply compensated PWM to each thruster and print values in a single row
				for thruster, val in zip(thruster_channels, compensatedPowerVals):
					set_throttle(thruster, val)
				last_valid_control_at = control_received_at
				failsafe_active = False

				# Send the commanded PWM pulse widths to the topside GUI. Keep this
				# list-based format so adding thrusters only requires extending labels
				# and values in this controller.
				labels = [f"T{i + 1}" for i in range(len(compensatedPowerVals))]
				telemetry = {
					"thrusters": [
						{"label": label, "pwm": int(round(val))}
						for label, val in zip(labels, compensatedPowerVals)
					]
				}
				try:
					telemetry_socket.sendto(json.dumps(telemetry).encode("utf-8"), telemetry_address)
				except OSError:
					# Telemetry is for display only; a network issue must not stop control.
					pass

				#print(*allPowerVals)

				# Print PWM values in a single row with labels
				labels = [f"T{i + 1}" for i in range(len(compensatedPowerVals))]
				print(f"Time:{time.time()} | " + " | ".join(f"{label}:{val}" for label, val in zip(labels, compensatedPowerVals)))

				# Print actual ESC values (duty cycle)
				esc_vals = [int(val / 10000 * 65536) for val in compensatedPowerVals]
				print(f"ESC Values: " + " | ".join(f"{label}:{val}" for label, val in zip(labels, esc_vals)))


			except Exception as exc:
				print(f"Thruster input/connection error: {exc}")
				raise
	finally:
		with ExitStack() as cleanup_stack:
			for resource in (
				clientSocket,
				telemetry_socket,
			):
				if resource is not None:
					cleanup_stack.callback(resource.close)
			cleanup_stack.callback(set_neutral, thruster_channels, neutral_pwm)

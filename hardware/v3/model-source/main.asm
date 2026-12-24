partdown 2
assembly "Camera Buddy V3" {
  // Base: stays still on the desk
  use foot = part("foot.part")
  use foot_tray = part("foot_tray.part")
  use ballast = part("ballast.part")
  use turntable = part("turntable.part")
  use pan_horn = part("pan_horn.part")
  // Turret: turns on the bearing
  use deck = part("deck.part")
  use bearing_top = part("bearing_top.part")
  use pan_servo = part("pan_servo.part")
  use splitter = part("splitter.part")
  use power_socket = part("power_socket.part")
  use usb_link = part("usb_link.part")
  use usb_plug_end = part("usb_plug_end.part")
  use raspi = part("raspi.part")
  use body = part("body.part")
  use speaker = part("speaker.part")
  use sound_card = part("sound_card.part")
  use radar = part("radar.part")
  use servo_board = part("servo_board.part")
  use arm_right = part("arm_right.part")
  use arm_left = part("arm_left.part")
  use tilt_horn = part("tilt_horn.part")
  // Head: tilts between the arms
  use head = part("head.part")
  use tilt_saddle = part("tilt_saddle.part")
  use tilt_servo = part("tilt_servo.part")
  use visor = part("visor.part")
  use camera = part("camera.part")
  use keeper = part("keeper.part")
  use screen = part("oled.part")
  use ring_carrier = part("ring_carrier.part")
  use halo = part("halo.part")
  use touch = part("touch.part")

  // The foot holds the bearing, the washers and the pan servo's horn, so no wire crosses the turntable
  joint tray_seat = fixed(foot.origin, foot_tray.origin, same_way: true)
  joint ballast_seat = fixed(foot.origin, ballast.origin, same_way: true)
  joint turntable_seat = fixed(foot.origin, turntable.origin, same_way: true)
  joint pan_horn_seat = fixed(foot.origin, pan_horn.origin, same_way: true)

  // Pan: the deck and everything on it turns; the servo hangs from the deck and pushes against its horn in the foot
  joint pan = revolute(foot.pan, deck.pan, same_way: true, limit: -90..90 deg, at: 0 deg)
  joint bearing_top_seat = fixed(deck.origin, bearing_top.origin, same_way: true)
  joint pan_servo_seat = fixed(deck.origin, pan_servo.origin, same_way: true)
  joint splitter_seat = fixed(deck.origin, splitter.origin, same_way: true)
  joint power_socket_seat = fixed(deck.origin, power_socket.origin, same_way: true)
  joint usb_link_seat = fixed(body.origin, usb_link.origin, same_way: true)
  joint usb_plug_end_seat = fixed(deck.origin, usb_plug_end.origin, same_way: true)
  joint pi_seat = fixed(deck.origin, raspi.origin, same_way: true)
  joint body_seat = fixed(deck.origin, body.origin, same_way: true)
  joint speaker_seat = fixed(body.origin, speaker.origin, same_way: true)
  joint sound_card_seat = fixed(body.origin, sound_card.origin, same_way: true)
  joint radar_seat = fixed(body.origin, radar.origin, same_way: true)
  joint servo_board_seat = fixed(body.origin, servo_board.origin, same_way: true)
  joint right_arm_seat = fixed(body.origin, arm_right.origin, same_way: true)
  joint left_arm_seat = fixed(body.origin, arm_left.origin, same_way: true)
  joint tilt_horn_seat = fixed(body.origin, tilt_horn.origin, same_way: true)

  // Tilt: positive looks up; the tilt servo rides in the head and pushes against its horn in the right arm
  joint tilt = revolute(body.tilt, head.tilt, same_way: true, limit: -10..35 deg, at: 0 deg)
  joint saddle_seat = fixed(head.origin, tilt_saddle.origin, same_way: true)
  joint tilt_servo_seat = fixed(head.origin, tilt_servo.origin, same_way: true)
  joint visor_seat = fixed(head.origin, visor.origin, same_way: true)
  joint camera_seat = fixed(head.origin, camera.origin, same_way: true)
  joint keeper_seat = fixed(head.origin, keeper.origin, same_way: true)
  joint screen_seat = fixed(head.origin, screen.origin, same_way: true)
  joint carrier_seat = fixed(head.origin, ring_carrier.origin, same_way: true)
  joint halo_seat = fixed(head.origin, halo.origin, same_way: true)
  joint touch_seat = fixed(head.origin, touch.origin, same_way: true)

  pose looking_up = [tilt: 30 deg]
  pose turned_left = [pan: 60 deg, tilt: 15 deg]
}

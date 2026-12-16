@
@ DO NOT MODIFY THIS FILE! It is auto-generated from data/maps/MazoraWailingForest/map.json
@

	.align 2

MazoraWailingForest_ObjectEvents:
	object_event 1, OBJ_EVENT_GFX_YOUNGSTER, 10, 11, 3, MOVEMENT_TYPE_FACE_DOWN, 0, 0, TRAINER_TYPE_NONE, 0, Incident_Stranger, 0
	object_event 2, OBJ_EVENT_GFX_ITEM_BALL, 9, 8, 3, MOVEMENT_TYPE_FACE_DOWN, 0, 0, TRAINER_TYPE_NONE, 0, Incident_Journal, FLAG_UNUSED_0x020
	object_event 3, OBJ_EVENT_GFX_SCIENTIST_1, 13, 5, 3, MOVEMENT_TYPE_FACE_DOWN, 0, 0, TRAINER_TYPE_NONE, 0, Incident_Echo, 0
	object_event 4, OBJ_EVENT_GFX_ITEM_BALL, 12, 17, 3, MOVEMENT_TYPE_FACE_DOWN, 0, 0, TRAINER_TYPE_NONE, 0, Incident_Supply, FLAG_UNUSED_0x021

MazoraWailingForest_MapBGEvents:
	bg_sign_event 6, 6, 0, BG_EVENT_PLAYER_FACING_ANY, Incident_StationSign

MazoraWailingForest_MapEvents::
	map_events MazoraWailingForest_ObjectEvents, NULL, NULL, MazoraWailingForest_MapBGEvents


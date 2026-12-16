@
@ DO NOT MODIFY THIS FILE! It is auto-generated from data/maps/MtEmber_RubyPath_B2F_Stairs_Frlg/map.json
@

	.align 2

MtEmber_RubyPath_B2F_Stairs_Frlg_ObjectEvents:
	object_event 1, OBJ_EVENT_GFX_BREAKABLE_ROCK_FRLG, 4, 3, 3, MOVEMENT_TYPE_LOOK_AROUND, 1, 1, TRAINER_TYPE_NONE, 0 | (ROCK_SMASH_ITEM_TABLE_COUNT << 8), EventScript_RockSmash, FLAG_TEMP_12
	object_event 2, OBJ_EVENT_GFX_BREAKABLE_ROCK_FRLG, 6, 2, 3, MOVEMENT_TYPE_LOOK_AROUND, 1, 1, TRAINER_TYPE_NONE, 0 | (ROCK_SMASH_ITEM_TABLE_COUNT << 8), EventScript_RockSmash, FLAG_TEMP_13

MtEmber_RubyPath_B2F_Stairs_Frlg_MapWarps:
	warp_def 6, 1, 0, 1, MAP_MT_EMBER_RUBY_PATH_B1F_STAIRS
	warp_def 1, 4, 0, 2, MAP_MT_EMBER_RUBY_PATH_1F

MtEmber_RubyPath_B2F_Stairs_Frlg_MapEvents::
	map_events MtEmber_RubyPath_B2F_Stairs_Frlg_ObjectEvents, MtEmber_RubyPath_B2F_Stairs_Frlg_MapWarps, NULL, NULL


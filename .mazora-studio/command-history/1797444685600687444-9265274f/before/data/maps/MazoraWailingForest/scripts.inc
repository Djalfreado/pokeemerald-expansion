MazoraWailingForest_MapScripts::
	.byte 0

Incident_ForestScene::
	lockall
	playse SE_THUNDER
	fadescreen FADE_TO_WHITE
	delay 12
	fadescreen FADE_FROM_WHITE
	applymovement LOCALID_PLAYER, Incident_PlayerLook
	applymovement 1, Incident_StrangerApproach
	waitmovement 0
	msgbox Incident_ForestSceneText, MSGBOX_DEFAULT
	closemessage
	setvar VAR_UNUSED_0x40F7, 2
	releaseall
	end
Incident_PlayerLook:
	face_up
	delay_16
	step_end
Incident_StrangerApproach:
	walk_down
	face_down
	step_end
Incident_Stranger::
	lock
	faceplayer
	goto_if_ge VAR_UNUSED_0x40F7, 3, Incident_StrangerAfter
	goto_if_eq VAR_UNUSED_0x40F7, 0, Incident_StrangerWait
	checktrainerflag TRAINER_CALVIN_1
	goto_if TRUE, Incident_StrangerWon
	msgbox Incident_StrangerTalk, MSGBOX_DEFAULT
	closemessage
	msgbox Incident_BattleChoice, MSGBOX_YESNO
	goto_if_eq VAR_RESULT, NO, Incident_StrangerWait
	closemessage
	trainerbattle_single TRAINER_CALVIN_1, Incident_BattleStart, Incident_BattleLost
	goto Incident_StrangerWon
Incident_StrangerWon:
	setvar VAR_UNUSED_0x40F7, 2
	msgbox Incident_BattleAfter, MSGBOX_DEFAULT
	release
	end
Incident_StrangerWait:
	msgbox Incident_NotReady, MSGBOX_DEFAULT
	release
	end
Incident_StrangerAfter:
	msgbox Incident_StrangerAfterText, MSGBOX_DEFAULT
	release
	end
Incident_Journal::
	lock
	checktrainerflag TRAINER_CALVIN_1
	goto_if FALSE, Incident_JournalBlocked
	msgbox Incident_Journal1, MSGBOX_DEFAULT
	closemessage
	playse SE_BANG
	delay 24
	msgbox Incident_Journal2, MSGBOX_DEFAULT
	closemessage
	setflag FLAG_UNUSED_0x020
	removeobject 2
	setvar VAR_UNUSED_0x40F7, 3
	msgbox Incident_Journal3, MSGBOX_DEFAULT
	release
	end
Incident_JournalBlocked:
	msgbox Incident_JournalBlockedText, MSGBOX_DEFAULT
	release
	end
Incident_Echo::
	lock
	faceplayer
	goto_if_ge VAR_UNUSED_0x40F7, 3, Incident_EchoAfter
	msgbox Incident_EchoText, MSGBOX_DEFAULT
	release
	end
Incident_EchoAfter:
	msgbox Incident_EchoAfterText, MSGBOX_DEFAULT
	release
	end
Incident_Supply::
	lock
	giveitem ITEM_POTION, 2
	goto_if_eq VAR_RESULT, FALSE, Incident_SupplyFull
	setflag FLAG_UNUSED_0x021
	removeobject 4
	release
	end
Incident_SupplyFull:
	msgbox Incident_SupplyFullText, MSGBOX_DEFAULT
	release
	end
Incident_StationSign::
	msgbox Incident_StationText, MSGBOX_SIGN
	end

Incident_ForestSceneText:
	.string "STRANGER: Stop.\p"
	.string "You are walking too loudly. The\n"
	.string "trees are listening.\p"
	.string "Come closer. I need to know you\n"
	.string "are real.$"

Incident_StrangerTalk:
	.string "STRANGER: My name is Niko. I was\n"
	.string "on the survey team.\p"
	.string "There are copies of us in these\n"
	.string "woods. They know everything we\l"
	.string "know.\p"
	.string "Except how to battle. That is\n"
	.string "how I tell them apart.$"

Incident_BattleChoice:
	.string "Will you battle Niko?$"

Incident_BattleStart:
	.string "NIKO: Show me you are real!$"

Incident_BattleLost:
	.string "...You really are new here.$"

Incident_BattleAfter:
	.string "NIKO: Good. You are not one of\n"
	.string "them.\p"
	.string "I hid the journal by the old\n"
	.string "station to the northwest.\p"
	.string "Read the last page. Then leave.$"

Incident_NotReady:
	.string "NIKO: Come back when you are\n"
	.string "ready.$"

Incident_StrangerAfterText:
	.string "NIKO: Go. Do not turn around.$"

Incident_JournalBlockedText:
	.string "A hand-written note: Niko has\n"
	.string "the key to the journal.$"

Incident_Journal1:
	.string "FIELD JOURNAL - DAY 04\p"
	.string "The subject remembers the survey\n"
	.string "team. It has started predicting\l"
	.string "our movements.\p"
	.string "We tried to leave. The same path\n"
	.string "brought us back.$"

Incident_Journal2:
	.string "FIELD JOURNAL - DAY 05\p"
	.string "Names of the next people due to\n"
	.string "arrive:\p"
	.string "VALE. {PLAYER}.\p"
	.string "Date of arrival: tomorrow.$"

Incident_Journal3:
	.string "You take the journal.\p"
	.string "One page comes loose. You put it\n"
	.string "in your pocket.\p"
	.string "Return to the lab in town.$"

Incident_EchoText:
	.string "RESEARCHER: What day is it?\p"
	.string "...\p"
	.string "What day is it?$"

Incident_EchoAfterText:
	.string "RESEARCHER: You already told me.\p"
	.string "You will tell me again.$"

Incident_SupplyFullText:
	.string "Your bag is full.$"

Incident_StationText:
	.string "SURVEY STATION 03\p"
	.string "The door is sealed from the\n"
	.string "inside.$"

---------------------------- MODULE Model ----------------------------
EXTENDS Naturals, TLC

VARIABLES stage, already_loaded, validation_result

Init ==
  /\ stage = "received"
  /\ already_loaded = "not_checked"
  /\ validation_result = "not_checked"

ReceiveTechnicalId ==
  /\ stage = "received"
  /\ stage' = "checking_loaded"
  /\ already_loaded' = already_loaded
  /\ validation_result' = validation_result

CheckAlreadyLoadedYes ==
  /\ stage = "checking_loaded"
  /\ already_loaded = "not_checked"
  /\ stage' = "sending_result"
  /\ already_loaded' = "yes"
  /\ validation_result' = validation_result

CheckAlreadyLoadedNo ==
  /\ stage = "checking_loaded"
  /\ already_loaded = "not_checked"
  /\ stage' = "loading"
  /\ already_loaded' = "no"
  /\ validation_result' = validation_result

LoadFile ==
  /\ stage = "loading"
  /\ already_loaded = "no"
  /\ stage' = "validating"
  /\ already_loaded' = already_loaded
  /\ validation_result' = validation_result

ValidatePassed ==
  /\ stage = "validating"
  /\ validation_result = "not_checked"
  /\ stage' = "sending_result"
  /\ already_loaded' = already_loaded
  /\ validation_result' = "passed"

ValidateFailed ==
  /\ stage = "validating"
  /\ validation_result = "not_checked"
  /\ stage' = "sending_result"
  /\ already_loaded' = already_loaded
  /\ validation_result' = "failed"

SendSuccessForAlreadyLoaded ==
  /\ stage = "sending_result"
  /\ already_loaded = "yes"
  /\ stage' = "done"
  /\ already_loaded' = already_loaded
  /\ validation_result' = validation_result

SendSuccessAfterValidation ==
  /\ stage = "sending_result"
  /\ validation_result = "passed"
  /\ stage' = "done"
  /\ already_loaded' = already_loaded
  /\ validation_result' = validation_result

SendErrorAfterValidation ==
  /\ stage = "sending_result"
  /\ validation_result = "failed"
  /\ stage' = "done"
  /\ already_loaded' = already_loaded
  /\ validation_result' = validation_result

Next ==
  \/ ReceiveTechnicalId
  \/ CheckAlreadyLoadedYes
  \/ CheckAlreadyLoadedNo
  \/ LoadFile
  \/ ValidatePassed
  \/ ValidateFailed
  \/ SendSuccessForAlreadyLoaded
  \/ SendSuccessAfterValidation
  \/ SendErrorAfterValidation

Spec == Init /\ [][Next]_<<stage, already_loaded, validation_result>>

P1 == ~((stage = "done") /\ (already_loaded = "yes"))

=======================================================================

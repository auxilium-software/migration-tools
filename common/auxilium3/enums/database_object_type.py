from enum import Enum


class DatabaseObjectType(str, Enum):
    User = "Auxilium.3.DatabaseObject.MariaDb.WithinTenancy.User"
    User_AdditionalProperty = "Auxilium.3.DatabaseObject.MariaDb.WithinTenancy.User.AdditionalProperty"
    User_File = "Auxilium.3.DatabaseObject.MariaDb.WithinTenancy.User.File"
    User_WemwbsAssessment = "Auxilium.3.DatabaseObject.MariaDb.WithinTenancy.User.WemwbsAssessment"

    Case = "Auxilium.3.DatabaseObject.MariaDb.WithinTenancy.Case"
    Case_AdditionalProperty = "Auxilium.3.DatabaseObject.MariaDb.WithinTenancy.Case.AdditionalProperty"
    Case_Worker = "Auxilium.3.DatabaseObject.MariaDb.WithinTenancy.Case.Worker"
    Case_Client = "Auxilium.3.DatabaseObject.MariaDb.WithinTenancy.Case.Client"
    Case_Message = "Auxilium.3.DatabaseObject.MariaDb.WithinTenancy.Case.Message"
    Case_File = "Auxilium.3.DatabaseObject.MariaDb.WithinTenancy.Case.File"
    Case_TimelineEntry = "Auxilium.3.DatabaseObject.MariaDb.WithinTenancy.Case.TimelineEntry"
    Case_Todo = "Auxilium.3.DatabaseObject.MariaDb.WithinTenancy.Case.Todo"

    Enumerator = "Auxilium.3.DatabaseObject.MariaDb.WithinTenancy.Enumerator"
    Enumerator_Translation = "Auxilium.3.DatabaseObject.MariaDb.WithinTenancy.Enumerator.Translation"
    Enumerator_Value = "Auxilium.3.DatabaseObject.MariaDb.WithinTenancy.Enumerator.Value"
    Enumerator_ValueTranslation = "Auxilium.3.DatabaseObject.MariaDb.WithinTenancy.Enumerator.ValueTranslation"
